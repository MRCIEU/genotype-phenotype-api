import Alpine from "alpinejs";
import constants from "./constants.js";
import * as d3 from "d3";
import graphTransformations from "./graphTransformations.js";
import manhattanGraph from "./manhattanGraph.js";

const DEFAULT_STUDY_P_VALUE = 0.00000005; // 5e-8
const RELAXED_STUDY_P_VALUE = 0.00015; // 1.5e-4

function escapeHtml(value) {
    if (value === null || value === undefined) return "";
    return String(value)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

export default {
    /**
     * If coloc/rare data exists but none pass the default study p-value (5e-8),
     * lower the graph option threshold to 1.5e-4 so something is shown on load.
     * With force, lower it whenever there is data, even if some passes the default.
     */
    relaxStudyPValueIfNeeded(colocGroups, rareResults, { force = false } = {}) {
        const colocs = colocGroups || [];
        const rares = rareResults || [];
        if (colocs.length === 0 && rares.length === 0) return false;

        const anyPassDefault = [...colocs, ...rares].some(
            entry => entry.min_p != null && entry.min_p <= DEFAULT_STUDY_P_VALUE
        );
        if (anyPassDefault && !force) return false;

        const store = Alpine.store("graphOptionStore");
        if (!store) return false;

        // Only auto-relax when still at the default threshold.
        if (store.pValueIndex !== 7 && store.pValue !== DEFAULT_STUDY_P_VALUE) return false;

        const relaxedIndex = store.pValueOptions?.indexOf(RELAXED_STUDY_P_VALUE) ?? 0;
        store.pValue = RELAXED_STUDY_P_VALUE;
        store.pValueIndex = relaxedIndex;

        const graphOptionsEl = document.getElementById("graphOptions");
        if (graphOptionsEl) {
            try {
                const localOptions = Alpine.$data(graphOptionsEl);
                if (localOptions) {
                    localOptions.pValue = RELAXED_STUDY_P_VALUE;
                    localOptions.pValueIndex = relaxedIndex;
                }
            } catch {
                // graph-options may not be Alpine-initialized yet; x-init syncs from store
            }
        }
        return true;
    },

    /**
     * Pleiotropy scores for a gene or variant, showing cis and cis+trans side by side.
     * Uses the genome-wide significant scores when the p-value threshold is 5e-8, and all results otherwise.
     */
    pleiotropyText(geneOrVariant) {
        if (!geneOrVariant) return "";
        const store = Alpine.store("graphOptionStore");
        const significance = store && store.pValue !== DEFAULT_STUDY_P_VALUE ? "all" : "gws";
        const categoriesCis = geneOrVariant[`distinct_trait_categories_cis_${significance}`];
        const categoriesCisTrans = geneOrVariant[`distinct_trait_categories_cis_trans_${significance}`];
        const genesCis = geneOrVariant[`distinct_protein_coding_genes_cis_${significance}`];
        const genesCisTrans = geneOrVariant[`distinct_protein_coding_genes_cis_trans_${significance}`];
        if ([categoriesCis, categoriesCisTrans, genesCis, genesCisTrans].some(score => score == null)) return "";

        return `Pleiotropy info: ${categoriesCis} cis / ${categoriesCisTrans} cis+trans trait categories, ${genesCis} cis / ${genesCisTrans} cis+trans protein coding genes`;
    },

    groupBySnp(data, type, id, displayFilters, userUpload = false) {
        id = parseInt(id);
        const shouldFilterById = type === "trait" || type === "gene";
        // For an upload trait, "this upload's own rows" are the ones sourced from the upload
        // itself (not an existing study) and owned by this specific upload id - gwas_upload_id
        // is null on existing rows and, for upload rows, is the id of whichever upload (the
        // one being viewed, or one it was compared against) the row actually belongs to.
        const matchesId = entry => {
            if (type === "gene") {
                return parseInt(entry.gene_id) === id || parseInt(entry.situated_gene_id) === id;
            }
            return userUpload
                ? entry.source === "upload" && parseInt(entry.gwas_upload_id) === id
                : parseInt(entry.trait_id) === id;
        };
        let groupedData = Object.groupBy(data, ({ display_snp }) => display_snp);

        groupedData = Object.entries(groupedData).filter(([_, group]) => {
            const hasId = shouldFilterById ? group.some(matchesId) : true;
            const hasTrait = displayFilters.traitName
                ? group.some(entry => entry.trait_name === displayFilters.traitName)
                : true;
            const hasGene = displayFilters.gene
                ? group.some(entry => entry.gene === displayFilters.gene || entry.situated_gene === displayFilters.gene)
                : true;

            const moreThanOneTrait = group.length > 1;
            return hasId && hasTrait && hasGene && moreThanOneTrait;
        });

        groupedData.sort((a, b) => {
            const aMinP = Math.min(
                ...a[1]
                    .filter(entry => (shouldFilterById ? matchesId(entry) : true) && entry.min_p !== null)
                    .map(entry => entry.min_p)
            );
            const bMinP = Math.min(
                ...b[1]
                    .filter(entry => (shouldFilterById ? matchesId(entry) : true) && entry.min_p !== null)
                    .map(entry => entry.min_p)
            );
            return (isNaN(aMinP) ? Infinity : aMinP) - (isNaN(bMinP) ? Infinity : bMinP);
        });

        return Object.fromEntries(groupedData);
    },

    /**
     * Lowest min_p per display_snp over the rows that includeRow accepts. Used to apply the study p-value per
     * group rather than per row, so a strong result isn't dropped when all its partner traits are weaker.
     */
    minPBySnp(rows, includeRow = () => true) {
        const minPBySnp = {};
        for (const row of rows) {
            if (!includeRow(row) || row.min_p == null) continue;
            minPBySnp[row.display_snp] = Math.min(minPBySnp[row.display_snp] ?? Infinity, row.min_p);
        }
        return minPBySnp;
    },

    handleColocGroupClick(displaySnp, variantType) {
        this.displayFilters.candidateSnp = displaySnp;
        const isColoc = variantType === constants.colors.dataTypes.common;
        const headerId = isColoc ? "coloc-table" : "rare-table";
        this.showTables.coloc = isColoc;
        this.showTables.rare = !isColoc;

        const scrollToHeader = (retries = 3) => {
            const headerElement = document.getElementById(headerId);
            if (headerElement && headerElement.offsetParent !== null) {
                const y = headerElement.getBoundingClientRect().top + window.pageYOffset - 80;
                window.scrollTo(0, y);
                return;
            }
            if (retries > 0) requestAnimationFrame(() => scrollToHeader(retries - 1));
        };

        this.$nextTick(() => scrollToHeader());
    },

    addColorForSNPs(entries) {
        return entries.map(entry => {
            const hash = [...entry.display_snp].reduce(
                (hash, char) => (hash * 31 + char.charCodeAt(0)) % constants.tableColors.length,
                0
            );
            return {
                ...entry,
                color: constants.tableColors[hash],
            };
        });
    },

    graphColor() {
        if (constants.darkMode) return constants.colors.textColors.dark;
        else return constants.colors.textColors.light;
    },

    getVariantTypeColor(variantType) {
        return this.variantTypes[variantType] || "#000000";
    },

    getResultColorType(type) {
        if (type === "coloc") return constants.colors.dataTypes.common;
        else if (type === "rare") return constants.colors.dataTypes.rare;
        else return constants.colors.dataTypes.common;
    },

    selectedTraitCategories(graphOptions) {
        const selectedCategories = new Set(
            Object.entries(graphOptions.categories).flatMap(([key, value]) => {
                if (typeof value === "object" && value !== null) {
                    return Object.entries(value)
                        .filter(([, v]) => v === true)
                        .map(([k]) => k);
                }
                if (value === true) return [key];
                return [];
            })
        );
        return selectedCategories;
    },

    getOrderedTraits(groupedData, options = {}) {
        const { excludeTrait, excludeGene, excludeRow } = options;

        const traitGroupCount = {};
        const geneGroupCount = {};

        for (const rows of Object.values(groupedData)) {
            const traitsInGroup = new Set();
            const genesInGroup = new Set();
            rows.forEach(r => {
                if (excludeRow && excludeRow(r)) return;
                if (r.data_type === "Phenotype" && r.trait_name) traitsInGroup.add(r.trait_name);
                if (r.gene && r.gene !== "NA") genesInGroup.add(r.gene);
                if (r.situated_gene && r.situated_gene !== "NA") genesInGroup.add(r.situated_gene);
            });
            traitsInGroup.forEach(t => {
                traitGroupCount[t] = (traitGroupCount[t] || 0) + 1;
            });
            genesInGroup.forEach(g => {
                geneGroupCount[g] = (geneGroupCount[g] || 0) + 1;
            });
        }

        const items = [];
        for (const [name, count] of Object.entries(traitGroupCount)) {
            if (name !== excludeTrait) items.push({ label: name, type: "trait", count });
        }
        for (const [name, count] of Object.entries(geneGroupCount)) {
            if (name !== excludeGene) items.push({ label: name, type: "gene", count });
        }
        items.sort((a, b) => b.count - a.count);
        return items;
    },

    buildFilterDropdownItems(orderedItems, searchText) {
        if (!orderedItems) return [];
        const text = searchText?.toLowerCase() || "";
        if (!text) return orderedItems;
        return orderedItems.filter(item => item.label.toLowerCase().includes(text));
    },

    getTraitListHTML(content) {
        const uniqueTraits = [
            ...new Set(content.map(s => (s.trait_name.length > 70 ? `${s.trait_name.slice(0, 70)}...` : s.trait_name))),
        ];
        const traitNames = uniqueTraits
            .slice(0, 9)
            .map(name => escapeHtml(name))
            .join("<br>");
        let tooltipContent = `<b>SNP: ${escapeHtml(content[0].display_snp)}</b><br>${traitNames}`;
        if (uniqueTraits.length > 10) {
            tooltipContent += `<br>${uniqueTraits.length - 10} more...`;
        }
        return tooltipContent;
    },

    initGraph(chartContainer, graphData, errorMessage, graphFunction) {
        if (errorMessage) {
            chartContainer.innerHTML =
                '<div class="notification is-danger is-light mt-4">' + escapeHtml(errorMessage) + "</div>";
            return;
        } else if (!graphData) {
            chartContainer.innerHTML = '<progress class="progress is-large is-info" max="100">60%</progress>';
            return;
        }

        // listen to resize events to redraw the graph
        window.addEventListener("resize", () => {
            clearTimeout(this.resizeTimer);
            this.resizeTimer = setTimeout(() => {
                graphFunction();
            }, 250);
        });

        graphFunction();
    },

    getTooltip(content, event) {
        d3.selectAll(".tooltip").remove();
        // If the tooltip would overflow the right edge, expand left
        // We need to allow the DOM to update so we can measure the tooltip, hence the setTimeout
        const tooltip = d3
            .select("body")
            .append("div")
            .attr("class", "tooltip")
            .style("display", "block")
            .style("position", "absolute")
            .style("background-color", "white")
            .style("opacity", "0.90")
            .style("padding", "5px")
            .style("border", "1px solid black")
            .style("border-radius", "5px")
            .style("visibility", "hidden")
            .style("z-index", "10")
            .html(content);

        setTimeout(() => {
            const tooltipNode = tooltip.node();
            const tooltipWidth = tooltipNode.offsetWidth;
            const windowWidth = window.innerWidth;
            let left = event.pageX + 10;

            if (left + tooltipWidth > windowWidth) {
                left = event.pageX - tooltipWidth - 10;
            }

            tooltip
                .style("left", `${left}px`)
                .style("top", `${event.pageY - 10}px`)
                .style("visibility", "visible");
        }, 0);
    },

    colocByPositionGraph() {
        const self = this;
        const genesInRegion = this.data.genes_in_region ? this.data.genes_in_region : this.data.gene.genes_in_region;
        const textColor = graphTransformations.graphColor();

        const container = document.getElementById("coloc-by-position-chart");
        container.innerHTML = "";

        const genes = genesInRegion.filter(gene => gene.minMbp <= this.maxMbp && gene.maxMbp >= this.minMbp);
        const geneLevels = assignGeneLevels(genes).length;

        const geneTrackMargin = { top: 40, height: 20 };
        const graphConstants = {
            width: container.clientWidth,
            // The gene track sits below the x-axis, so the bottom margin grows with its number of rows
            outerMargin: {
                top: 45,
                right: 60,
                bottom: geneTrackMargin.top + geneLevels * (geneTrackMargin.height + 5) + 50,
                left: 80,
            },
            geneTrackMargin,
        };
        const innerWidth = graphConstants.width - graphConstants.outerMargin.left - graphConstants.outerMargin.right;
        const innerHeight = 300;
        const totalWidth = graphConstants.width;
        const totalHeight = graphConstants.outerMargin.top + innerHeight + graphConstants.outerMargin.bottom;

        // On the gene page a circle's height is the lowest p of the gene's own rows, as gene or situated gene (as the
        // trait page uses the trait's own row, and matching gene.js's p-value filter), falling back to the whole
        // group's lowest p. The region page has no focus gene, so a circle's height is the group's second-lowest p:
        // the strength at which at least two traits share the signal. This stops a single very strong row (often a
        // methylation p of 0) from pinning the circle to the top of the axis.
        const geneId = this.data.gene ? parseInt(this.data.gene.id) : null;
        const snpGroups = Object.entries(this.filteredData.groupedResults).map(([snp, studies]) => {
            const variant = this.data.variants.find(variant => variant.display_snp === snp);
            const ownStudies =
                geneId !== null
                    ? studies.filter(s => parseInt(s.gene_id) === geneId || parseInt(s.situated_gene_id) === geneId)
                    : [];
            const pValues = (ownStudies.length > 0 ? ownStudies : studies)
                .filter(s => s.min_p != null)
                .map(s => s.min_p);
            let heightP = Math.min(...pValues);
            if (geneId === null && pValues.length > 1) {
                heightP = pValues.sort((a, b) => a - b)[1];
            }
            let lp = 0;
            if (heightP === 0) {
                lp = 300;
            } else if (Number.isFinite(heightP)) {
                lp = -Math.log10(heightP);
            }
            return {
                snp,
                studies,
                variant: variant,
                bp: variant ? variant.bp / 1000000 : 0,
                lp,
            };
        });

        const xScale = d3.scaleLinear().domain([this.minMbp, this.maxMbp]).nice().range([0, innerWidth]);

        // Create a container div to hold both Canvas and SVG
        const containerDiv = d3
            .select("#coloc-by-position-chart")
            .append("div")
            .style("position", "relative")
            .style("width", totalWidth + "px")
            .style("height", totalHeight + "px");

        // Create Canvas container for interactive circles
        const canvas = containerDiv
            .append("canvas")
            .attr("width", totalWidth)
            .attr("height", totalHeight)
            .style("display", "block")
            .style("position", "relative")
            .style("z-index", "2")
            .node();

        const ctx = canvas.getContext("2d");

        // Create SVG container for static elements (axes, labels, legend)
        const svg = containerDiv
            .append("svg")
            .attr("width", totalWidth)
            .attr("height", totalHeight)
            .attr("viewBox", `0 0 ${totalWidth} ${totalHeight}`)
            .style("position", "absolute")
            .style("top", "0")
            .style("left", "0")
            .style("z-index", "1")
            .style("pointer-events", "none"); // Make SVG non-interactive

        // Create separate interactive SVG layer for gene rectangles (above canvas)
        const interactiveSvg = containerDiv
            .append("svg")
            .attr("width", totalWidth)
            .attr("height", totalHeight)
            .attr("viewBox", `0 0 ${totalWidth} ${totalHeight}`)
            .style("position", "absolute")
            .style("top", "0")
            .style("left", "0")
            .style("z-index", "3")
            .style("pointer-events", "none"); // Only gene rectangles will have pointer events

        // Create main plot group for SVG
        const plotGroup = svg
            .append("g")
            .attr("transform", `translate(${graphConstants.outerMargin.left},${graphConstants.outerMargin.top})`);

        // Fake peaks go first so the axes draw over them; filled in once the circle positions are known
        const peaksGroup = plotGroup.append("g").attr("class", "fake-peaks");

        // Y-axis and reference lines, shared with the trait page
        const yAxisMeta = manhattanGraph.lpYAxis(
            Math.min(Math.max(Math.ceil(Math.max(0, ...snpGroups.map(g => g.lp)) * 1.05), 10), 300)
        );
        const { lpToY, maxLp } = manhattanGraph.drawLpAxis(plotGroup, yAxisMeta, innerWidth, innerHeight, textColor);

        // Prepare circle data for Canvas rendering
        const canvasCircles = snpGroups.map(d => {
            const baseRadius = 2;
            const radius =
                d.studies.length > 0 ? Math.min(baseRadius + Math.sqrt(d.studies.length) * 1.5, 10) : baseRadius;
            const x = xScale(d.bp);
            // Clipped circles are nudged below the top of the axis, as on the trait page
            let y = lpToY(Math.min(d.lp, maxLp));
            if (d.lp > maxLp) {
                y = y + 8;
            }

            return {
                ...d,
                x,
                y,
                radius,
                fillColor: graphTransformations.getResultColorType(d.studies[0].type),
            };
        });

        // Only common (coloc) circles get a fake peak; rare circles float at their p-value, as on the trait page.
        // No noise floor here, as QTLs have a lot of missing data so a genome-wide-style floor would mislead
        const towers = canvasCircles
            .filter(c => c.studies[0].type === "coloc")
            .map(c => ({ x: c.x, lp: Math.min(c.lp, maxLp) }));
        peaksGroup.html(
            manhattanGraph.fakePeaksPolygon({
                pxStart: 0,
                pxEnd: innerWidth,
                towers,
                lpToY,
                baselineY: innerHeight,
                halfWidth: 12,
                seed: 1,
                showFloor: false,
            })
        );

        // Draw the x-axis to SVG
        const xAxisGroup = plotGroup
            .append("g")
            .attr("class", "x-axis")
            .attr("transform", `translate(0,${innerHeight})`)
            .call(d3.axisBottom(xScale));
        xAxisGroup
            .selectAll("text")
            .style("text-anchor", "end")
            .style("fill", textColor)
            .attr("dx", "-.8em")
            .attr("dy", ".15em")
            .attr("transform", "rotate(-65)");
        xAxisGroup.selectAll("line, path").style("stroke", textColor);

        // Function to detect overlaps and assign vertical levels to gene rectangles
        function assignGeneLevels(genes) {
            let levels = [];
            genes.forEach(gene => {
                let level = 0;
                while (true) {
                    const hasOverlap = levels[level]?.some(
                        existingGene => !(gene.stop < existingGene.start || gene.start > existingGene.stop)
                    );

                    if (!hasOverlap) {
                        if (!levels[level]) levels[level] = [];
                        levels[level].push(gene);
                        gene.level = level;
                        break;
                    }
                    level++;
                }
            });
            return levels;
        }

        function renderLegend() {
            // Legend sits above the plot so it doesn't cover circles clipped at the top of the axis
            manhattanGraph.drawLegend(
                ctx,
                graphConstants.outerMargin.left + innerWidth,
                graphConstants.outerMargin.top - 25,
                textColor
            );

            // X-axis label
            plotGroup
                .append("text")
                .attr("x", innerWidth / 2)
                .attr("y", innerHeight + graphConstants.outerMargin.bottom - 10)
                .style("text-anchor", "middle")
                .style("fill", textColor)
                .text("Genomic Position (MB)");

            // Reset button (needs to be interactive, so put in interactive SVG layer above canvas)
            // Clear any existing reset button first
            interactivePlotGroup.selectAll(".reset-button-group").remove();

            if (
                self.displayFilters.gene !== null ||
                self.displayFilters.traitName !== null ||
                self.displayFilters.candidateSnp !== null
            ) {
                const btnX = innerWidth / 2 + 90;
                const btnY = innerHeight + graphConstants.outerMargin.bottom - 25;
                const btnWidth = 90;
                const btnHeight = 22;
                // Use adaptive colors for button background
                const buttonBgColor = constants.darkMode ? "#2d2d2d" : "#ffffff";
                const buttonBorderColor = constants.darkMode ? "#666666" : "#b5b5b5";

                const resetButtonGroup = interactivePlotGroup
                    .append("g")
                    .attr("class", "reset-button-group")
                    .style("pointer-events", "all");
                resetButtonGroup
                    .append("rect")
                    .attr("x", btnX)
                    .attr("y", btnY)
                    .attr("width", btnWidth)
                    .attr("height", btnHeight)
                    .attr("rx", 6)
                    .attr("fill", buttonBgColor)
                    .attr("stroke", buttonBorderColor)
                    .style("cursor", "pointer")
                    .on("click", () => self.removeDisplayFilters());
                resetButtonGroup
                    .append("text")
                    .attr("x", btnX + btnWidth / 2)
                    .attr("y", btnY + btnHeight / 2 + 3)
                    .attr("text-anchor", "middle")
                    .attr("alignment-baseline", "middle")
                    .attr("font-size", 13)
                    .attr("fill", textColor)
                    .attr("class", "button is-small")
                    .style("cursor", "pointer")
                    .text("Reset Display")
                    .on("click", () => self.removeDisplayFilters());
            }
        }

        let highlightedCircle = null;

        // Canvas rendering functions
        const renderCanvas = () => {
            // Clear canvas
            ctx.clearRect(0, 0, totalWidth, totalHeight);
        };

        const renderCircles = () => {
            ctx.save();
            ctx.translate(graphConstants.outerMargin.left, graphConstants.outerMargin.top);

            canvasCircles.forEach(circle => {
                const isHighlighted = highlightedCircle && circle.snp === highlightedCircle.snp;
                const radius = isHighlighted ? circle.radius + 8 : circle.radius;

                ctx.beginPath();
                ctx.arc(circle.x, circle.y, radius, 0, 2 * Math.PI);
                ctx.fillStyle = isHighlighted ? constants.colors.dataTypes.highlighted : circle.fillColor;
                ctx.fill();
                ctx.strokeStyle = "#fff";
                ctx.lineWidth = 1.5;
                ctx.stroke();
            });

            ctx.restore();
        };

        // Mouse interaction handling
        const getMousePos = e => {
            const rect = canvas.getBoundingClientRect();
            return {
                x: e.clientX - rect.left,
                y: e.clientY - rect.top,
            };
        };

        const getCircleAt = (x, y) => {
            const plotX = x - graphConstants.outerMargin.left;
            const plotY = y - graphConstants.outerMargin.top;

            for (let i = canvasCircles.length - 1; i >= 0; i--) {
                const circle = canvasCircles[i];
                const distance = Math.sqrt((plotX - circle.x) ** 2 + (plotY - circle.y) ** 2);
                if (distance <= circle.radius + 5) {
                    return circle;
                }
            }
            return null;
        };

        // Mouse event handlers
        canvas.addEventListener("mousemove", e => {
            const mousePos = getMousePos(e);
            const circle = getCircleAt(mousePos.x, mousePos.y);

            if (circle) {
                canvas.style.cursor = "pointer";
                if (highlightedCircle !== circle) {
                    highlightedCircle = circle;
                    renderCanvas();
                    renderCircles();
                    renderLegend();

                    const tooltipContent = graphTransformations.getTraitListHTML(circle.studies);
                    graphTransformations.getTooltip(tooltipContent, e);
                }
            } else {
                canvas.style.cursor = "default";
                if (highlightedCircle) {
                    highlightedCircle = null;
                    renderCanvas();
                    renderCircles();
                    renderLegend();
                    d3.selectAll(".tooltip").remove();
                }
            }
        });

        canvas.addEventListener("click", e => {
            const mousePos = getMousePos(e);
            const circle = getCircleAt(mousePos.x, mousePos.y);

            if (circle) {
                const firstStudy = circle.studies && circle.studies.length > 0 ? circle.studies[0] : null;
                const variantType =
                    firstStudy && firstStudy.coloc_group_id
                        ? constants.colors.dataTypes.common
                        : constants.colors.dataTypes.rare;
                graphTransformations.handleColocGroupClick.bind(this)(circle.snp, variantType);
                d3.selectAll(".tooltip").remove();
            }
        });

        const geneTrackY = innerHeight + graphConstants.geneTrackMargin.top;

        // Recede non-focus genes on the gene page (`focus` set in gene.js). Region view has no focus — keep full palette.
        const hasFocusGene = genes.some(g => g.focus);
        const otherGeneFill = "#c6c6cc";
        const otherGeneStroke = "#a8aab0";
        const paletteLen = constants.colors.palette.length;

        function geneFill(d, i) {
            if (!hasFocusGene || d.focus) return constants.colors.palette[i % paletteLen];
            if (self.displayFilters.gene === d.gene) return constants.colors.palette[i % paletteLen];
            return otherGeneFill;
        }
        function geneStroke(d) {
            if (!hasFocusGene) return d.focus ? textColor : null;
            if (d.focus) return textColor;
            if (self.displayFilters.gene === d.gene) return textColor;
            return otherGeneStroke;
        }
        function geneStrokeWidth(d) {
            if (!hasFocusGene) return 3;
            if (d.focus) return 3;
            if (self.displayFilters.gene === d.gene) return 2;
            return 1;
        }
        function geneOpacity(d) {
            if (!hasFocusGene) return 0.7;
            if (d.focus) return 0.92;
            if (self.displayFilters.gene === d.gene) return 0.88;
            return 0.62;
        }
        function applyGeneRectAttrs(rectSel) {
            rectSel.each(function (d) {
                const i = genes.indexOf(d);
                d3.select(this)
                    .attr("fill", geneFill(d, i))
                    .attr("stroke", geneStroke(d))
                    .attr("stroke-width", geneStrokeWidth(d))
                    .attr("opacity", geneOpacity(d));
            });
        }

        // Gene rectangles need to be interactive, so put them in a separate interactive SVG layer above canvas
        const interactivePlotGroup = interactiveSvg
            .append("g")
            .attr("transform", `translate(${graphConstants.outerMargin.left},${graphConstants.outerMargin.top})`)
            .style("pointer-events", "none"); // Group level is none, but rectangles will have all
        const geneGroup = interactivePlotGroup.append("g").attr("class", "gene-track").style("pointer-events", "all");

        geneGroup
            .selectAll(".gene-rect")
            .data(genes)
            .enter()
            .append("rect")
            .attr("class", "gene-rect")
            .attr("x", d => xScale(d.start / 1000000))
            .attr("y", d => geneTrackY + d.level * (graphConstants.geneTrackMargin.height + 5))
            .attr("width", d => xScale(d.stop / 1000000) - xScale(d.start / 1000000))
            .attr("height", graphConstants.geneTrackMargin.height)
            .each(function () {
                applyGeneRectAttrs(d3.select(this));
            })
            .on("mouseover", (event, d) => {
                const i = genes.indexOf(d);
                graphTransformations.getTooltip(`Gene: ${d.gene}`, event);
                const el = d3.select(event.target);
                el.style("cursor", "pointer").attr("stroke", "#808080").attr("stroke-width", 3);
                if (hasFocusGene && !d.focus) {
                    el.attr("fill", constants.colors.palette[i % paletteLen]).attr("opacity", 0.9);
                }
            })
            .on("click", (_, d) => {
                self.displayFilters.gene = d.gene;
                applyGeneRectAttrs(geneGroup.selectAll(".gene-rect"));
            })
            .on("mouseout", function () {
                d3.selectAll(".tooltip").remove();
                const rect = d3.select(this);
                const d = rect.datum();
                rect.attr("stroke", geneStroke(d)).attr("stroke-width", geneStrokeWidth(d));
                const i = genes.indexOf(d);
                rect.attr("fill", geneFill(d, i)).attr("opacity", geneOpacity(d));
            });

        // Initial render
        renderCanvas();
        renderCircles();
        renderLegend();
    },
};
