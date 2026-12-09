import * as d3 from "d3";
import constants from "./constants.js";
import graphTransformations from "./graphTransformations.js";
import manhattanGraph from "./manhattanGraph.js";

const genomeGraph = {
    /**
     * Interactive 22-chromosome Manhattan chart (full genome view; click a chromosome to zoom in), shared by the
     * trait and gene pages. Each circleData row needs chr, bp, min_p, display_snp, coloc_group_id and _group (the
     * rows in its SNP group). component is the page's Alpine component, for its displayFilters, removeDisplayFilters
     * and the table scroll in handleColocGroupClick. highlightRegion ({ chr, start, stop, label }) optionally marks
     * a region, e.g. the gene itself on the gene page.
     */
    draw({ container, svgs, circleData, component, highlightRegion = null }) {
        let self = component;
        const graphConstants = {
            // Extra bottom room for the highlighted region's name tag, which sits below the graph
            margin: { top: 20, right: 20, bottom: highlightRegion ? 80 : 60, left: 80 },
        };
        const textColor = graphTransformations.graphColor();

        // Get container dimensions
        const containerWidth = container.clientWidth;
        const aspectRatio = svgs.metadata.svg_height / svgs.metadata.svg_width;
        const width = containerWidth - graphConstants.margin.left - graphConstants.margin.right;
        const height = width * aspectRatio;

        // Shared variables for circle size calculations
        let radiusInfo = {
            minGroupSize: 0,
            maxGroupSize: 0,
            minRadius: 0,
            maxRadius: 0,
        };

        if (circleData.length > 0) {
            const groupSizes = circleData.map(d => d._group.length);
            radiusInfo.minGroupSize = Math.min(...groupSizes);
            radiusInfo.maxGroupSize = Math.max(...groupSizes);
            radiusInfo.minRadius = 3;
            radiusInfo.maxRadius = Math.min(radiusInfo.maxGroupSize + 2, 20);
        }

        // Create a container div to hold both Canvas and SVG
        const containerDiv = d3
            .select(container)
            .append("div")
            .style("position", "relative")
            .style("width", width + graphConstants.margin.left + graphConstants.margin.right + "px")
            .style("height", height + graphConstants.margin.top + graphConstants.margin.bottom + "px");

        // Create Canvas container
        const canvas = containerDiv
            .append("canvas")
            .attr("width", width + graphConstants.margin.left + graphConstants.margin.right)
            .attr("height", height + graphConstants.margin.top + graphConstants.margin.bottom)
            .style("display", "block")
            .style("position", "relative")
            .style("z-index", "2")
            .node();

        const ctx = canvas.getContext("2d");

        // Create SVG container for embedded SVG content (positioned behind Canvas)
        const svg = containerDiv
            .append("svg")
            .attr("width", width + graphConstants.margin.left + graphConstants.margin.right)
            .attr("height", height + graphConstants.margin.top + graphConstants.margin.bottom)
            .attr(
                "viewBox",
                `0 0 ${width + graphConstants.margin.left + graphConstants.margin.right} ${height + graphConstants.margin.top + graphConstants.margin.bottom}`
            )
            .style("position", "absolute")
            .style("top", "0")
            .style("left", "0")
            .style("z-index", "1")
            .style("pointer-events", "none"); // Make SVG non-interactive

        // Create separate interactive SVG layer for buttons (above canvas)
        const interactiveSvg = containerDiv
            .append("svg")
            .attr("width", width + graphConstants.margin.left + graphConstants.margin.right)
            .attr("height", height + graphConstants.margin.top + graphConstants.margin.bottom)
            .attr(
                "viewBox",
                `0 0 ${width + graphConstants.margin.left + graphConstants.margin.right} ${height + graphConstants.margin.top + graphConstants.margin.bottom}`
            )
            .style("position", "absolute")
            .style("top", "0")
            .style("left", "0")
            .style("z-index", "3")
            .style("pointer-events", "none"); // Only button will have pointer events

        // Create main plot group for SVG (for embedded content only)
        const plotGroup = svg
            .append("g")
            .attr("transform", `translate(${graphConstants.margin.left},${graphConstants.margin.top})`);

        // Create interactive plot group for buttons
        const interactivePlotGroup = interactiveSvg
            .append("g")
            .attr("transform", `translate(${graphConstants.margin.left},${graphConstants.margin.top})`)
            .style("pointer-events", "none"); // Group level is none, but button will have all

        // Create a foreignObject to properly embed the SVG
        const foreignObject = plotGroup
            .append("foreignObject")
            .attr("width", width)
            .attr("height", height)
            .attr("overflow", "hidden");

        // Add chromosome backgrounds for ALL chromosomes (behind canvas in main SVG)
        const chrBackgrounds = plotGroup.append("g").attr("class", "chr-backgrounds").style("pointer-events", "all");

        // Optional highlighted region (e.g. the gene on the gene page), behind the canvas so circles stay on top
        const highlightGroup = plotGroup.append("g").attr("class", "highlight-region");

        // Add chromosome labels (will be drawn on canvas)
        const chrLabels = plotGroup.append("g").attr("class", "chr-labels");

        // Y-axis and reference lines (behind Canvas)
        const { lpToY, maxLp } = manhattanGraph.drawLpAxis(plotGroup, svgs.metadata.y_axis, width, height, textColor);

        // Canvas rendering functions
        const renderCanvas = () => {
            // Clear canvas with transparent background
            ctx.clearRect(0, 0, canvas.width, canvas.height);
        };

        // Store circle data for Canvas rendering
        let canvasCircles = [];
        let highlightedCircle = null;
        let hoveredChromosome = null;
        let chromosomeRects = null;

        const renderLegend = () => {
            manhattanGraph.drawLegend(
                ctx,
                graphConstants.margin.left + width,
                graphConstants.margin.top - 10,
                textColor
            );
        };

        const renderCircles = () => {
            ctx.save();
            ctx.translate(graphConstants.margin.left, graphConstants.margin.top);

            canvasCircles.forEach(circle => {
                const isHighlighted = highlightedCircle && circle.display_snp === highlightedCircle.display_snp;
                const radius = isHighlighted ? circle.radius + 8 : circle.radius;

                ctx.beginPath();
                ctx.arc(circle.x, circle.y, radius, 0, 2 * Math.PI);
                ctx.fillStyle = circle.fillColor;
                ctx.fill();
                ctx.strokeStyle = "#fff";
                ctx.lineWidth = 1.5;
                ctx.stroke();
            });

            ctx.restore();
        };

        const getMousePos = e => {
            const rect = canvas.getBoundingClientRect();
            return {
                x: e.clientX - rect.left,
                y: e.clientY - rect.top,
            };
        };

        const getCircleAt = (x, y) => {
            const plotX = x - graphConstants.margin.left;
            const plotY = y - graphConstants.margin.top;

            for (let i = canvasCircles.length - 1; i >= 0; i--) {
                const circle = canvasCircles[i];
                const distance = Math.sqrt((plotX - circle.x) ** 2 + (plotY - circle.y) ** 2);
                if (distance <= circle.radius + 5) {
                    return circle;
                }
            }
            return null;
        };

        const getChromosomeAt = (x, y) => {
            const plotX = x - graphConstants.margin.left;
            const plotY = y - graphConstants.margin.top;

            if (plotY < 0 || plotY > height) return null;

            for (const chr of svgs.metadata.x_axis) {
                const xStart = (chr.pixel_start / svgs.metadata.svg_width) * width;
                const xEnd = (chr.pixel_end / svgs.metadata.svg_width) * width;

                if (plotX >= xStart && plotX <= xEnd) {
                    return chr;
                }
            }
            return null;
        };

        canvas.addEventListener("mousemove", e => {
            const mousePos = getMousePos(e);
            const circle = getCircleAt(mousePos.x, mousePos.y);

            if (circle) {
                canvas.style.cursor = "pointer";
                if (hoveredChromosome !== null) {
                    if (chromosomeRects) {
                        chromosomeRects.each(function (d) {
                            if (d.CHR === hoveredChromosome.CHR) {
                                const i = svgs.metadata.x_axis.indexOf(d);
                                const chrBgColor1 = constants.darkMode ? "#3a3a3a" : "#e5e5e5";
                                const chrBgColor2 = constants.darkMode ? "#2d2d2d" : "#ffffff";
                                d3.select(this)
                                    .transition()
                                    .duration(200)
                                    .attr("fill", i % 2 === 0 ? chrBgColor1 : chrBgColor2);
                            }
                        });
                    }
                    hoveredChromosome = null;
                }
                if (highlightedCircle !== circle) {
                    highlightedCircle = circle;
                    renderCanvas();
                    renderCircles();
                    renderLegend();

                    const tooltipContent = graphTransformations.getTraitListHTML(circle._group);
                    graphTransformations.getTooltip(tooltipContent, e);
                }
            } else {
                if (self.displayFilters.view === "full" || self.displayFilters.chr === null) {
                    const chr = getChromosomeAt(mousePos.x, mousePos.y);
                    if (chr) {
                        canvas.style.cursor = "grab";
                        if (hoveredChromosome?.CHR !== chr.CHR) {
                            if (hoveredChromosome !== null && chromosomeRects) {
                                chromosomeRects.each(function (d) {
                                    if (d.CHR === hoveredChromosome.CHR) {
                                        const i = svgs.metadata.x_axis.indexOf(d);
                                        const chrBgColor1 = constants.darkMode ? "#3a3a3a" : "#e5e5e5";
                                        const chrBgColor2 = constants.darkMode ? "#2d2d2d" : "#ffffff";
                                        d3.select(this)
                                            .transition()
                                            .duration(200)
                                            .attr("fill", i % 2 === 0 ? chrBgColor1 : chrBgColor2);
                                    }
                                });
                            }
                            hoveredChromosome = chr;
                            if (chromosomeRects) {
                                const chrHoverColor = constants.darkMode ? "#4a5a6a" : "#e6f3ff";
                                chromosomeRects.each(function (d) {
                                    if (d.CHR === chr.CHR) {
                                        d3.select(this).transition().duration(200).attr("fill", chrHoverColor);
                                    }
                                });
                            }
                        }
                    } else {
                        canvas.style.cursor = "default";
                        if (hoveredChromosome !== null) {
                            if (chromosomeRects) {
                                chromosomeRects.each(function (d) {
                                    if (d.CHR === hoveredChromosome.CHR) {
                                        const i = svgs.metadata.x_axis.indexOf(d);
                                        const chrBgColor1 = constants.darkMode ? "#3a3a3a" : "#e5e5e5";
                                        const chrBgColor2 = constants.darkMode ? "#2d2d2d" : "#ffffff";
                                        d3.select(this)
                                            .transition()
                                            .duration(200)
                                            .attr("fill", i % 2 === 0 ? chrBgColor1 : chrBgColor2);
                                    }
                                });
                            }
                            hoveredChromosome = null;
                        }
                    }
                } else {
                    canvas.style.cursor = "default";
                }
                if (highlightedCircle) {
                    highlightedCircle = null;
                    renderCanvas();
                    renderCircles();
                    renderLegend();
                    d3.selectAll(".tooltip").remove();
                }
            }
        });

        canvas.addEventListener("mousedown", () => {
            if (hoveredChromosome) {
                canvas.style.cursor = "grabbing";
            }
        });

        canvas.addEventListener("mouseup", () => {
            if (hoveredChromosome) {
                canvas.style.cursor = "grab";
            }
        });

        canvas.addEventListener("click", e => {
            const mousePos = getMousePos(e);
            const circle = getCircleAt(mousePos.x, mousePos.y);

            if (circle) {
                const variantType = circle.coloc_group_id
                    ? constants.colors.dataTypes.common
                    : constants.colors.dataTypes.rare;
                graphTransformations.handleColocGroupClick.bind(self)(circle.display_snp, variantType);
                d3.selectAll(".tooltip").remove();
            } else {
                if (self.displayFilters.view === "full" || self.displayFilters.chr === null) {
                    const chr = getChromosomeAt(mousePos.x, mousePos.y);
                    if (chr) {
                        self.displayFilters.view = "chromosome";
                        self.displayFilters.chr = chr.CHR;
                        self.displayFilters.candidateSnp = null;
                    }
                }
            }
        });

        function renderResetDisplayButton() {
            interactivePlotGroup.selectAll(".reset-button-group").remove();

            if (
                self.displayFilters.chr !== null ||
                self.displayFilters.candidateSnp !== null ||
                self.displayFilters.traitName !== null
            ) {
                const btnX = width / 2 + 60;
                const btnY = height + 25;
                const btnWidth = 90;
                const btnHeight = 22;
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

        // Marks highlightRegion with a translucent band (wide enough to see at genome scale) and a name tag
        function renderHighlightRegion(isChromosomeView) {
            highlightGroup.selectAll("*").remove();
            if (!highlightRegion) return;
            const chrMeta = svgs.metadata.x_axis.find(chr => chr.CHR == highlightRegion.chr);
            if (!chrMeta || (isChromosomeView && highlightRegion.chr != self.displayFilters.chr)) return;

            // Same x positions as the circles in each view
            const chrLength = chrMeta.bp_end - chrMeta.bp_start;
            const bpToX = bp =>
                isChromosomeView
                    ? (bp / chrLength) * width
                    : ((chrMeta.pixel_start + (bp / chrLength) * (chrMeta.pixel_end - chrMeta.pixel_start)) /
                          svgs.metadata.svg_width) *
                      width;
            const startX = bpToX(highlightRegion.start);
            const endX = bpToX(highlightRegion.stop);
            const bandWidth = Math.max(endX - startX, 6);
            const centreX = (startX + endX) / 2;
            const accent = constants.colors.palette[4];

            highlightGroup
                .append("rect")
                .attr("x", centreX - bandWidth / 2)
                .attr("y", 0)
                .attr("width", bandWidth)
                .attr("height", height)
                .attr("fill", accent)
                .attr("fill-opacity", 0.35)
                .attr("stroke", accent)
                .attr("stroke-width", 1.5);

            // Name tag below the graph (under the chromosome labels and axis title) so it's never covered by circles
            // or peaks, with a small marker pointing up at the band. Kept within the plot's width
            const tagText = highlightGroup
                .append("text")
                .attr("y", height + 67)
                .attr("text-anchor", "middle")
                .style("font-size", "12px")
                .style("font-weight", "bold")
                .style("fill", "#363636")
                .text(highlightRegion.label);
            const textWidth = tagText.node().getComputedTextLength();
            const tagX = Math.min(Math.max(centreX, textWidth / 2 + 4), width - textWidth / 2 - 4);
            tagText.attr("x", tagX);
            highlightGroup
                .insert("rect", "text")
                .attr("x", tagX - textWidth / 2 - 4)
                .attr("y", height + 54)
                .attr("width", textWidth + 8)
                .attr("height", 18)
                .attr("rx", 3)
                .attr("fill", accent);
            highlightGroup
                .append("path")
                .attr(
                    "d",
                    `M ${centreX} ${height + 47} L ${centreX - 5} ${height + 54} L ${centreX + 5} ${height + 54} Z`
                )
                .attr("fill", accent);
        }

        function loadSvg(specificSvg) {
            if (!specificSvg) return;

            foreignObject.selectAll("*").remove();
            const parser = new DOMParser();
            const svgDoc = parser.parseFromString(specificSvg, "image/svg+xml");
            const importedSvg = svgDoc.documentElement;

            importedSvg.removeAttribute("width");
            importedSvg.removeAttribute("height");
            importedSvg.setAttribute("preserveAspectRatio", "xMidYMid meet");
            importedSvg.setAttribute("viewBox", `0 0 ${svgs.metadata.svg_width} ${svgs.metadata.svg_height}`);
            importedSvg.style.pointerEvents = "none";

            foreignObject.node().appendChild(importedSvg);
        }

        function calculateDynamicCircleRadius(groupSize) {
            if (radiusInfo.maxGroupSize === 0 || radiusInfo.minRadius === 0) {
                return 5;
            }
            if (radiusInfo.maxGroupSize === radiusInfo.minGroupSize) {
                return (radiusInfo.minRadius + radiusInfo.maxRadius) / 2;
            }
            const normalizedSize =
                (groupSize - radiusInfo.minGroupSize) / (radiusInfo.maxGroupSize - radiusInfo.minGroupSize);
            const radius = radiusInfo.minRadius + normalizedSize * (radiusInfo.maxRadius - radiusInfo.minRadius);
            return Math.min(Math.max(radius, radiusInfo.minRadius), radiusInfo.maxRadius);
        }

        function renderChromosomeView() {
            const chrMeta = svgs.metadata.x_axis.find(chr => chr.CHR == self.displayFilters.chr);
            const chrSvg = svgs.chromosomes[`chr${self.displayFilters.chr}`];
            loadSvg(chrSvg);

            const xScale = d3.scaleLinear().domain([chrMeta.bp_start, chrMeta.bp_end]).range([0, width]);

            const xAxis = d3.axisBottom(xScale).ticks(0).tickSize(0);
            const xAxisGroup = plotGroup.append("g").attr("transform", `translate(0,${height})`).call(xAxis);
            xAxisGroup.selectAll("line, path").style("stroke", textColor);
            plotGroup
                .append("text")
                .attr("x", width / 2)
                .attr("y", height + 40)
                .style("text-anchor", "middle")
                .style("font-size", "14px")
                .style("fill", textColor)
                .text(`Chromosome ${self.displayFilters.chr}`);

            chrLabels
                .selectAll("text")
                .data(svgs.metadata.x_axis)
                .join("text")
                .transition()
                .duration(500)
                .attr("opacity", 0);

            chrBackgrounds.selectAll("rect").remove();
            hoveredChromosome = null;

            renderResetDisplayButton();
            renderHighlightRegion(true);

            const chrCircleData = circleData.filter(study => study.chr == self.displayFilters.chr);
            canvasCircles = chrCircleData.map(d => {
                const chrMeta = svgs.metadata.x_axis.find(chr => chr.CHR == d.chr);
                const bpPosition = d.bp / (chrMeta.bp_end - chrMeta.bp_start);
                const x = bpPosition * width;
                const yValue = -Math.log10(d.min_p);
                const clippedYValue = Math.max(0, Math.min(maxLp, yValue));
                let y = lpToY(clippedYValue);
                if (yValue > maxLp) {
                    y = y + 8;
                }
                const radius = calculateDynamicCircleRadius(d._group.length);

                let fillColor;
                if (d.display_snp === self.displayFilters.candidateSnp) {
                    fillColor = constants.colors.dataTypes.highlighted;
                } else if (d.coloc_group_id) {
                    fillColor = constants.colors.dataTypes.common;
                } else {
                    fillColor = constants.colors.dataTypes.rare;
                }

                return {
                    ...d,
                    x,
                    y,
                    yValue,
                    radius,
                    fillColor,
                };
            });

            renderCanvas();
            renderCircles();
            renderLegend();
        }

        function renderFullView() {
            loadSvg(svgs.full);

            const xScale = d3
                .scaleLinear()
                .domain([0, svgs.metadata.x_axis[svgs.metadata.x_axis.length - 1].bp_end])
                .range([0, width]);
            const xAxis = d3.axisBottom(xScale).ticks(0).tickSize(0);
            const xAxisGroup = plotGroup.append("g").attr("transform", `translate(0,${height})`).call(xAxis);
            xAxisGroup.selectAll("line, path").style("stroke", textColor);
            plotGroup
                .append("text")
                .attr("x", width / 2)
                .attr("y", height + 40)
                .style("text-anchor", "middle")
                .style("font-size", "14px")
                .style("fill", textColor)
                .text("Chromosome");

            renderResetDisplayButton();

            chrBackgrounds.selectAll("rect").remove();

            const chrBgColor1 = constants.darkMode ? "#3a3a3a" : "#e5e5e5";
            const chrBgColor2 = constants.darkMode ? "#2d2d2d" : "#ffffff";

            chromosomeRects = chrBackgrounds
                .selectAll("rect")
                .data(svgs.metadata.x_axis)
                .enter()
                .append("rect")
                .attr("x", chr => {
                    const xStart = (chr.pixel_start / svgs.metadata.svg_width) * width;
                    return xStart;
                })
                .attr("y", 0)
                .attr("width", chr => {
                    const xStart = (chr.pixel_start / svgs.metadata.svg_width) * width;
                    const xEnd = (chr.pixel_end / svgs.metadata.svg_width) * width;
                    return xEnd - xStart;
                })
                .attr("height", height)
                .attr("fill", (_, i) => (i % 2 === 0 ? chrBgColor1 : chrBgColor2))
                .attr("opacity", 0.5);

            renderHighlightRegion(false);

            svgs.metadata.x_axis.forEach(chr => {
                const xPos = ((chr.pixel_start + chr.pixel_end) / 2 / svgs.metadata.svg_width) * width;
                const label = chrLabels
                    .append("text")
                    .attr("x", xPos)
                    .attr("y", height + 20)
                    .style("text-anchor", "middle")
                    .style("font-size", "10px")
                    .style("fill", textColor)
                    .text(chr.CHR);
                label.transition().duration(500).attr("opacity", 1);
            });
            if (circleData.length > 0) {
                canvasCircles = circleData.map(d => {
                    const chrMeta = svgs.metadata.x_axis.find(chr => chr.CHR == d.chr);
                    const chrLength = chrMeta.bp_end - chrMeta.bp_start;
                    const bpRatio = d.bp / chrLength;
                    const x =
                        ((chrMeta.pixel_start + bpRatio * (chrMeta.pixel_end - chrMeta.pixel_start)) /
                            svgs.metadata.svg_width) *
                        width;
                    const yValue = -Math.log10(d.min_p);
                    const clippedYValue = Math.max(0, Math.min(maxLp, yValue));
                    let y = lpToY(clippedYValue);
                    if (yValue > maxLp) {
                        y = y + 8;
                    }
                    const radius = calculateDynamicCircleRadius(d._group.length);

                    let fillColor;
                    if (d.display_snp === self.displayFilters.candidateSnp) {
                        fillColor = constants.colors.dataTypes.highlighted;
                    } else if (d.coloc_group_id) {
                        fillColor = constants.colors.dataTypes.common;
                    } else {
                        fillColor = constants.colors.dataTypes.rare;
                    }

                    return {
                        ...d,
                        x,
                        y,
                        yValue,
                        radius,
                        fillColor,
                    };
                });

                // Render everything on Canvas
                renderCanvas();
                renderCircles();
                renderLegend();
            }
        }

        // Initial render
        renderCanvas();
        renderLegend();

        if (self.displayFilters.view === "chromosome" && self.displayFilters.chr) {
            renderChromosomeView();
        } else {
            renderFullView();
        }
    },
};

export default genomeGraph;
