import JSZip from "jszip";
import * as d3 from "d3";
import { stringify } from "flatted";

import graphTransformations from "./graphTransformations.js";
import constants from "./constants.js";
import downloads from "./downloads.js";
import defaultManhattanMetadata from "../assets/images/traits/gwas_metadata.json";

export default function trait() {
    return {
        constants: constants,
        userUpload: false,
        data: null,
        filteredData: {
            coloc_groups: null,
            groupedColocs: null,
            rare: null,
            groupedRare: null,
        },
        svgs: {
            metadata: null,
            full: null,
            chromosomes: {},
        },
        showTables: {
            coloc: true,
            rare: true,
        },
        displayFilters: {
            view: "full",
            chr: null,
            candidateSnp: null,
            traitName: null,
            gene: null,
        },
        traitSearch: {
            text: "",
            showDropDown: false,
            orderedTraits: null,
        },
        totalColocGroups: 0,
        totalRareGroups: 0,
        /** True when trait has no Manhattan SVG zip (e.g. rare-only GWAS); plot is canvas + axes only. */
        svgAssetsMissing: false,
        errorMessage: null,
        downloadClicked: false,
        rPackageModalOpen: false,
        deleteModalOpen: false,
        deleteEmail: "",
        deleteError: null,
        deleteInProgress: false,

        async loadData() {
            let traitId = new URLSearchParams(location.search).get("id");
            let traitUrl = constants.apiUrl + "/traits/" + traitId;

            const guidRegex = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;
            if (traitId && guidRegex.test(traitId)) {
                this.userUpload = true;
                traitUrl = constants.apiUrl + "/gwas/" + traitId;
            }

            try {
                const response = await fetch(traitUrl);
                const bodyText = await response.text();
                const data = this.tryParseJson(bodyText);
                if (!response.ok) {
                    this.errorMessage = `Failed to load data: ${response.status} ${response.statusText}`;
                    return;
                }
                if (!data) {
                    this.errorMessage =
                        "Failed to load data: server did not return JSON (check API URL and that the backend is running).";
                    return;
                }

                this.data = data;
                await this.getSvgData(this.data.trait.id);

                document.title = "GPMap: " + (this.userUpload ? this.data.trait.name : this.data.trait.trait_name);

                this.transformDataForGraphs();
            } catch (error) {
                console.error(error);
                this.errorMessage = `Failed to load data: ${error.status} ${error.statusText}`;
            }
        },

        transformDataForGraphs() {
            // Count frequency of each id in colocs and scale between 2 and 10
            const [scaledMinNumStudies, scaledMaxNumStudies] = [2, 10];
            const colocGroups = this.data.coloc_groups || [];
            const idFrequencies = colocGroups.reduce((acc, obj) => {
                if (obj.coloc_group_id) {
                    acc[obj.coloc_group_id] = (acc[obj.coloc_group_id] || 0) + 1;
                }
                return acc;
            }, {});

            // Get min and max frequencies
            const frequencies = Object.values(idFrequencies);
            const minNumStudies = frequencies.length > 0 ? Math.min(...frequencies) : 0;
            const maxNumStudies = frequencies.length > 0 ? Math.max(...frequencies) : 0;

            this.data.study_extractions = (this.data.study_extractions || []).map(se => {
                se.MbP = se.bp / 1000000;
                se.chrText = "CHR ".concat(se.chr);
                se.ignore = false;
                return se;
            });
            this.data.rare_results = (this.data.rare_results || []).map(r => {
                r.MbP = r.bp / 1000000;
                r.chrText = "CHR ".concat(r.chr);
                r.ignore = false;
                return r;
            });
            this.data.coloc_groups = (this.data.coloc_groups || []).map(c => {
                c.MbP = c.bp / 1000000;
                c.chrText = "CHR ".concat(c.chr);
                c.annotationColor =
                    constants.colors.palette[Math.floor(Math.random() * constants.colors.palette.length)];
                c.ignore = false;
                if (minNumStudies === maxNumStudies) {
                    c.scaledNumStudies = 4;
                } else {
                    c.scaledNumStudies =
                        ((idFrequencies[c.coloc_group_id] - minNumStudies) / (maxNumStudies - minNumStudies)) *
                            (scaledMaxNumStudies - scaledMinNumStudies) +
                        scaledMinNumStudies;
                }
                return c;
            });
            this.data.coloc_groups.sort((a, b) => a.chr > b.chr);
            graphTransformations.relaxStudyPValueIfNeeded(this.data.coloc_groups, this.data.rare_results);
        },

        filterDataForGraphs() {
            if (!this.data) return;
            const graphOptions = Alpine.store("graphOptionStore");
            const selectedCategories = graphTransformations.selectedTraitCategories(graphOptions);

            this.filteredData.coloc_groups = (this.data.coloc_groups || []).filter(coloc => {
                if (this.userUpload) return true;
                let graphOptionFilters =
                    coloc.min_p <= graphOptions.pValue &&
                    (graphOptions.includeTrans ? true : coloc.cis_trans !== "trans") &&
                    (coloc.trait_id === this.data.trait.id ||
                        (graphOptions.traitType === "all"
                            ? true
                            : graphOptions.traitType === "molecular"
                              ? coloc.data_type !== "Phenotype"
                              : graphOptions.traitType === "phenotype"
                                ? coloc.data_type === "Phenotype"
                                : true));
                let displayFilters = this.displayFilters.chr !== null ? coloc.chr == this.displayFilters.chr : true;

                let categoryFilters = true;
                if (selectedCategories.size > 0) {
                    categoryFilters =
                        selectedCategories.has(coloc.trait_category) || coloc.trait_id === this.data.trait.id;
                }

                return graphOptionFilters && displayFilters && categoryFilters;
            });

            this.filteredData.rare = (this.data.rare_results || []).filter(rare => {
                const graphOptionFilters =
                    rare.min_p <= graphOptions.pValue &&
                    (graphOptions.includeTrans ? true : rare.cis_trans !== "trans") &&
                    (graphOptions.traitType === "all" || graphOptions.traitType === "phenotype");
                return graphOptionFilters;
            });

            this.filteredData.groupedColocs = graphTransformations.groupBySnp(
                this.filteredData.coloc_groups,
                "trait",
                this.data.trait.id,
                this.displayFilters,
                this.userUpload
            );
            this.filteredData.groupedRare = graphTransformations.groupBySnp(
                this.filteredData.rare,
                "trait",
                this.data.trait.id,
                this.displayFilters,
                this.userUpload
            );

            const dropdownColocs = graphTransformations.groupBySnp(
                this.filteredData.coloc_groups,
                "trait",
                this.data.trait.id,
                {},
                this.userUpload
            );
            const dropdownRare = graphTransformations.groupBySnp(
                this.filteredData.rare,
                "trait",
                this.data.trait.id,
                {},
                this.userUpload
            );
            this.totalColocGroups = Object.keys(dropdownColocs).length;
            this.totalRareGroups = Object.keys(dropdownRare).length;
            // Exclude the page's own trait from the dropdown. For uploads, do it by identity
            // (source + gwas_upload_id) rather than name - a compared upload can share the
            // primary upload's name and must still show up as its own dropdown entry.
            const excludeOptions = this.userUpload
                ? { excludeRow: r => r.source === "upload" && r.gwas_upload_id === this.data.trait.id }
                : { excludeTrait: this.data.trait.trait_name };
            this.traitSearch.orderedTraits = graphTransformations.getOrderedTraits(
                { ...dropdownColocs, ...dropdownRare },
                excludeOptions
            );
        },

        /**
         * Genome-wide axis layout when trait-specific _metadata.json is not published (e.g. rare GWAS only).
         * Uses bundled gwas_metadata.json for x_axis / dimensions; y-axis max from coloc + rare p-values.
         */
        buildSyntheticManhattanMetadata() {
            const meta = structuredClone(defaultManhattanMetadata);
            // For uploads, fit the y-axis to the upload's own rows only, as coloc_groups also holds the
            // other studies in each group and their stronger hits would squash the upload's peaks
            const rows = this.userUpload
                ? (this.data?.coloc_groups ?? []).filter(
                      c => c.source === "upload" && c.gwas_upload_id === this.data.trait.id
                  )
                : [...(this.data?.coloc_groups ?? []), ...(this.data?.rare_results ?? [])];
            let maxLp = 10;
            for (const r of rows) {
                if (r.min_p != null && r.min_p > 0 && Number.isFinite(r.min_p)) {
                    maxLp = Math.max(maxLp, -Math.log10(r.min_p));
                }
            }
            maxLp = Math.min(Math.max(Math.ceil(maxLp * 1.05), 10), 300);
            // Set explicitly (linear, no ticks) so compression fields from the bundled metadata aren't carried over
            meta.y_axis = { max_lp: maxLp, min_lp: 0, min_lp_pixel: 500, max_lp_pixel: 0 };
            // Uploads use the same log compression above 50 as the pipeline SVGs, so strong hits don't flatten the rest
            if (this.userUpload && maxLp > 50) {
                meta.y_axis.scale = "log_compressed";
                meta.y_axis.compression_start_lp = 50;
                meta.y_axis.compressed_max_lp = 50 + 50 * Math.log(maxLp / 50);
                meta.y_axis.ticks = [0, 10, 20, 30, 40, 50, 100, 200, 300]
                    .filter(lp => lp <= maxLp)
                    .map(lp => ({ lp }));
            }
            return meta;
        },

        /**
         * Uploads have no pipeline Manhattan SVGs, so draw illustrative ones in the same grey style:
         * a low jagged floor plus a jittered parabolic tower whose tip sits at each of the upload's lead SNPs.
         */
        buildSyntheticManhattanSvgs(metadata) {
            const svgWidth = metadata.svg_width;
            const svgHeight = metadata.svg_height;
            const yAxisMeta = metadata.y_axis;

            // Same y mapping as getTraitGraph (compressLp + yScale), so tower tips line up with the circles
            const isCompressed = yAxisMeta.scale === "log_compressed";
            const compressionStart = yAxisMeta.compression_start_lp ?? 50;
            const maxLp = Math.min(yAxisMeta.max_lp, 300);
            const yDomainMax = yAxisMeta.compressed_max_lp ?? maxLp;
            const compressLp = lp => {
                if (!isCompressed || lp <= compressionStart) return lp;
                return compressionStart + compressionStart * Math.log(lp / compressionStart);
            };
            const lpToY = lp => svgHeight * (1 - compressLp(lp) / yDomainMax);

            // One peak per locus: the upload's own lead SNP
            const peaksBySnp = {};
            for (const c of this.data?.coloc_groups ?? []) {
                if (c.source !== "upload" || c.gwas_upload_id !== this.data.trait.id) continue;
                if (c.min_p == null || !(c.min_p >= 0)) continue;
                const existing = peaksBySnp[c.display_snp];
                if (!existing || c.min_p < existing.min_p) peaksBySnp[c.display_snp] = c;
            }
            const peaks = Object.values(peaksBySnp);

            const buildPolygon = (pxStart, pxEnd, chrPeaks, bpToPx, halfWidth) => {
                const towers = chrPeaks.map(p => ({
                    x: bpToPx(p.bp),
                    lp: Math.min(-Math.log10(p.min_p), maxLp),
                }));
                const xs = [];
                for (let x = pxStart; x < pxEnd; x += 0.5) xs.push(x);
                xs.push(pxEnd);
                towers.forEach(t => xs.push(t.x));
                xs.sort((a, b) => a - b);

                const points = xs.map(x => {
                    // Noise floor stays under the suggestive line (lp 4) so it never looks like an extra hit
                    let lp = 1 + Math.random() ** 2 * 2.5;
                    for (const t of towers) {
                        const d = Math.abs(x - t.x) / halfWidth;
                        if (d === 0) {
                            lp = Math.max(lp, t.lp);
                        } else if (d < 1) {
                            lp = Math.max(lp, t.lp * (1 - d) ** 2 * (0.7 + 0.3 * Math.random()));
                        }
                    }
                    return `${x.toFixed(2)},${lpToY(lp).toFixed(2)}`;
                });

                return `<polygon points="${pxStart},${svgHeight} ${points.join(" ")} ${pxEnd},${svgHeight}" style="fill: #7F7F7F; stroke: #7F7F7F; stroke-width: 0.5;" />`;
            };
            const wrapSvg = content =>
                `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${svgWidth} ${svgHeight}">${content}</svg>`;

            const fullPolygons = [];
            const chromosomes = {};
            for (const chr of metadata.x_axis) {
                const chrPeaks = peaks.filter(p => p.chr == chr.CHR);
                const chrLength = chr.bp_end - chr.bp_start;
                // Same x positions as renderFullView and renderChromosomeView use for the circles
                fullPolygons.push(
                    buildPolygon(
                        chr.pixel_start,
                        chr.pixel_end,
                        chrPeaks,
                        bp => chr.pixel_start + (bp / chrLength) * (chr.pixel_end - chr.pixel_start),
                        7
                    )
                );
                chromosomes[`chr${chr.CHR}`] = wrapSvg(
                    buildPolygon(0, svgWidth, chrPeaks, bp => (bp / chrLength) * svgWidth, 14)
                );
            }

            return { full: wrapSvg(fullPolygons.join("")), chromosomes };
        },

        async getSvgData(traitId) {
            this.svgAssetsMissing = false;
            if (this.userUpload) {
                const metadata = this.buildSyntheticManhattanMetadata();
                this.svgs = { metadata, ...this.buildSyntheticManhattanSvgs(metadata) };
                return;
            }

            // Dev server only ships test Manhattan assets as gwas_* / short_gwas_*; map any trait id to those.
            // Production uses real trait id paths on the CDN.
            let assetTraitId = traitId;
            if (constants.isLocal) {
                // Only this trait's own coloc results; coloc_groups also contains the other traits in each group
                const colocGroups = (this.data?.coloc_groups ?? []).filter(coloc => coloc.trait_id === traitId);
                const minP = colocGroups.reduce((min, se) => Math.min(min, se.min_p), Infinity);
                // gwas_* is the log-compressed (> 50 -log10 p) test asset, short_gwas_* the linear one
                assetTraitId = minP < 1e-50 ? "gwas" : "short_gwas";
            }

            const metadataUrl = `${constants.assetBaseUrl}/traits/${assetTraitId}_metadata.json`;
            const svgsUrl = `${constants.assetBaseUrl}/traits/${assetTraitId}_svgs.zip`;

            const metaResp = await fetch(metadataUrl);
            const metaText = await metaResp.text();
            const metadata = this.tryParseJson(metaText);
            const metadataLooksValid =
                metadata &&
                typeof metadata === "object" &&
                Array.isArray(metadata.x_axis) &&
                metadata.y_axis &&
                Number.isFinite(metadata.svg_width);

            if (!metaResp.ok || !metadataLooksValid) {
                // 404, HTML SPA fallback, or invalid body: use synthetic axes (e.g. rare-only GWAS with no CDN assets).
                this.svgs = {
                    metadata: this.buildSyntheticManhattanMetadata(),
                    full: null,
                    chromosomes: {},
                };
                this.svgAssetsMissing = true;
                return;
            }

            this.svgs.metadata = metadata;
            this.svgs.full = null;
            this.svgs.chromosomes = {};

            const zipResp = await fetch(svgsUrl);
            if (!zipResp.ok) {
                this.svgAssetsMissing = true;
                return;
            }

            const zipBlob = await zipResp.blob();
            const zip = await JSZip.loadAsync(zipBlob);

            for (const [filename, file] of Object.entries(zip.files)) {
                if (filename.endsWith(".svg")) {
                    const svgContent = await file.async("text");
                    if (filename.includes("chr")) {
                        const m = filename.match(/chr(\d+)\.svg/);
                        if (m) {
                            this.svgs.chromosomes[`chr${m[1]}`] = svgContent;
                        }
                    } else {
                        this.svgs.full = svgContent;
                    }
                }
            }

            this.svgAssetsMissing = !this.svgs.full && Object.keys(this.svgs.chromosomes).length === 0;
        },

        openRPackageModal() {
            this.rPackageModalOpen = true;
        },

        closeRPackageModal() {
            this.rPackageModalOpen = false;
        },

        openDeleteModal() {
            this.deleteEmail = "";
            this.deleteError = null;
            this.deleteModalOpen = true;
        },

        closeDeleteModal() {
            this.deleteModalOpen = false;
            this.deleteEmail = "";
            this.deleteError = null;
        },

        async deleteGwas() {
            const traitId = new URLSearchParams(location.search).get("id");
            this.deleteInProgress = true;
            this.deleteError = null;
            try {
                const response = await fetch(constants.apiUrl + "/gwas/" + traitId, {
                    method: "DELETE",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ email: this.deleteEmail }),
                });
                if (!response.ok) {
                    const data = this.tryParseJson(await response.text());
                    this.deleteError = (data && data.detail) || `Failed to delete GWAS: ${response.status}`;
                    return;
                }
                window.location.href = "index.html";
            } catch (error) {
                console.error("Error deleting GWAS:", error);
                this.deleteError = "Error deleting GWAS. Please try again.";
            } finally {
                this.deleteInProgress = false;
            }
        },

        async downloadDataOnly() {
            const traitId = new URLSearchParams(location.search).get("id");
            await downloads.downloadTraitData(traitId, this.userUpload);
            this.downloadClicked = true;
        },

        async downloadDataAndGWAS() {
            if (this.userUpload) {
                let traitId = new URLSearchParams(location.search).get("id");
                try {
                    await this.downloadDataOnly();
                    const response = await fetch(constants.apiUrl + "/gwas/" + traitId + "/summary-stats");
                    if (!response.ok) {
                        this.errorMessage = `Failed to get summary stats: ${response.status} ${response.statusText}`;
                        return;
                    }
                    const blob = await response.blob();
                    const sanitizedName = this.data.trait.name.replace(/[^a-zA-Z0-9_-]+/g, "_").replace(/^_+|_+$/g, "");
                    downloads.downloadBlob(blob, `gpmap_${sanitizedName}_gwas_with_lbfs.tsv.gz`);
                } catch (error) {
                    console.error("Error downloading GWAS data:", error);
                    this.errorMessage = "Error initiating download. Please try again.";
                }
            }
        },

        get showResults() {
            if (this.userUpload) return this.data && this.data.trait.status === "completed";
            return true;
        },

        get getStudyToDisplay() {
            let text = "Trait: ";
            if (this.data === null) return text + "...";
            if (this.userUpload) {
                return "GWAS Upload: " + this.data.trait.name;
            }

            return text + this.data.trait.trait_name;
        },

        get getUploadStatus() {
            let text = "Status: ";
            if (this.data === null) return text + "...";
            text += this.data.trait.status;
            return text;
        },

        get getTraitInfo() {
            if (this.data === null) return { common: null, rare: null };
            if (this.userUpload) {
                return {
                    common: { sampleSize: this.data.trait.sample_size.toLocaleString(), url: null },
                    rare: null,
                };
            }
            return {
                common: this.data.trait.common_study
                    ? {
                          sampleSize: this.data.trait.common_study.sample_size.toLocaleString(),
                          url: this.data.trait.common_study.url,
                      }
                    : null,
                rare: this.data.trait.rare_study
                    ? {
                          sampleSize: this.data.trait.rare_study.sample_size.toLocaleString(),
                          url: this.data.trait.rare_study.url,
                      }
                    : null,
            };
        },

        get getStudySourceLink() {
            if (this.data === null || this.userUpload || !this.data.trait.pipeline_id) return null;
            const traitForUrl = this.data.trait.pipeline_id.replace(/-/g, (match, offset) => {
                // Count dashes before current position
                const dashesBefore = (this.data.trait.pipeline_id.substring(0, offset).match(/-/g) || []).length;
                return dashesBefore >= 2 ? "_" : match;
            });
            return "https://opengwas.io/datasets/" + traitForUrl;
        },

        getTraitsToFilterBy() {
            return graphTransformations.buildFilterDropdownItems(this.traitSearch.orderedTraits, this.traitSearch.text);
        },

        filterByTrait(item) {
            if (!item) return;
            if (item.type === "trait") {
                this.displayFilters.traitName = item.label;
                this.displayFilters.gene = null;
            } else if (item.type === "gene") {
                this.displayFilters.gene = item.label;
                this.displayFilters.traitName = null;
            }
            this.traitSearch.text = item.label;
            this.traitSearch.showDropDown = false;
        },

        tryParseJson(text) {
            if (text == null || text === "") return null;
            try {
                return JSON.parse(text);
            } catch {
                return null;
            }
        },

        removeDisplayFilters() {
            this.downloadClicked = false;
            this.displayFilters = {
                view: "full",
                chr: null,
                candidateSnp: null,
                traitName: null,
                gene: null,
            };
            this.traitSearch.text = "";
        },

        getColocTableGroupEntries() {
            if (!this.filteredData.coloc_groups || this.filteredData.coloc_groups.length === 0) {
                return [];
            }

            let tableData = this.filteredData.coloc_groups.filter(coloc => {
                if (this.displayFilters.chr !== null) return coloc.chr == this.displayFilters.chr;
                return true;
            });

            // Always keep the page's own trait/upload rows, even when a trait name/gene filter
            // is active. For uploads, a trait_name match is unreliable (a compared upload or an
            // existing study can share the same name) - source + gwas_upload_id is exact.
            const isPageTraitRow = this.userUpload
                ? c => c.source === "upload" && c.gwas_upload_id === this.data.trait.id
                : c => c.trait_name === this.data.trait.trait_name;

            if (this.displayFilters.traitName) {
                tableData = tableData.filter(c => c.trait_name === this.displayFilters.traitName || isPageTraitRow(c));
            }

            if (this.displayFilters.gene) {
                const filterGene = this.displayFilters.gene;
                tableData = tableData.filter(
                    c => c.gene === filterGene || c.situated_gene === filterGene || isPageTraitRow(c)
                );
            }

            tableData = graphTransformations.addColorForSNPs(tableData);
            let groupedData = graphTransformations.groupBySnp(
                tableData,
                "trait",
                this.data.trait.id,
                this.displayFilters,
                this.userUpload
            );

            if (this.displayFilters.candidateSnp) {
                const key = this.displayFilters.candidateSnp;
                groupedData = groupedData[key] ? { [key]: groupedData[key] } : {};
            }

            return Object.entries(groupedData);
        },

        get getDataForColocTable() {
            const entries = this.getColocTableGroupEntries();
            if (this.displayFilters.traitName || this.displayFilters.gene) {
                return stringify(Object.fromEntries(entries));
            }
            const max = this.constants.maxResultTableGroups;
            return stringify(Object.fromEntries(entries.slice(0, max)));
        },

        get colocTableTruncated() {
            if (this.displayFilters.traitName || this.displayFilters.gene) return false;
            return this.getColocTableGroupEntries().length > this.constants.maxResultTableGroups;
        },

        get doRareResultsExist() {
            return this.data && this.data.trait.rare_study;
        },

        getRareTableGroupEntries() {
            if (!this.filteredData.rare || this.filteredData.rare.length === 0) {
                return [];
            }

            let tableData = this.filteredData.rare.filter(rare => {
                if (this.displayFilters.chr !== null) return rare.chr == this.displayFilters.chr;
                return true;
            });

            if (this.displayFilters.traitName) {
                const pageTrait = this.userUpload ? this.data.trait.name : this.data.trait.trait_name;
                tableData = tableData.filter(
                    r => r.trait_name === this.displayFilters.traitName || r.trait_name === pageTrait
                );
            }

            if (this.displayFilters.gene) {
                const filterGene = this.displayFilters.gene;
                const pageTrait = this.userUpload ? this.data.trait.name : this.data.trait.trait_name;
                tableData = tableData.filter(
                    r => r.gene === filterGene || r.situated_gene === filterGene || r.trait_name === pageTrait
                );
            }

            tableData = graphTransformations.addColorForSNPs(tableData);
            let groupedData = graphTransformations.groupBySnp(
                tableData,
                "trait",
                this.data.trait.id,
                this.displayFilters,
                this.userUpload
            );

            if (this.displayFilters.candidateSnp) {
                const key = this.displayFilters.candidateSnp;
                groupedData = groupedData[key] ? { [key]: groupedData[key] } : {};
            }

            return Object.entries(groupedData);
        },

        get getDataForRareTable() {
            const entries = this.getRareTableGroupEntries();
            if (this.displayFilters.traitName || this.displayFilters.gene) {
                return stringify(Object.fromEntries(entries));
            }
            const max = this.constants.maxResultTableGroups;
            return stringify(Object.fromEntries(entries.slice(0, max)));
        },

        get rareTableTruncated() {
            if (this.displayFilters.traitName || this.displayFilters.gene) return false;
            return this.getRareTableGroupEntries().length > this.constants.maxResultTableGroups;
        },

        initTraitGraph() {
            this.filterDataForGraphs();
            if (this.userUpload && !this.showResults) return;
            const chartContainer = document.getElementById("trait-chart");
            graphTransformations.initGraph(chartContainer, this.data, this.errorMessage, () => this.getTraitGraph());
        },

        getTraitGraph() {
            if (!this.svgs.metadata) return;

            const chartContainer = document.getElementById("trait-chart");
            chartContainer.innerHTML = "";

            let self = this;
            const graphConstants = {
                margin: { top: 20, right: 20, bottom: 60, left: 80 },
                legend: { width: 450, height: 20 },
            };
            const textColor = graphTransformations.graphColor();

            // Get container dimensions
            const containerWidth = chartContainer.clientWidth;
            const aspectRatio = self.svgs.metadata.svg_height / self.svgs.metadata.svg_width;
            const width = containerWidth - graphConstants.margin.left - graphConstants.margin.right;
            const height = width * aspectRatio;

            // Shared variables for circle size calculations
            let circleData = [];
            let radiusInfo = {
                minGroupSize: 0,
                maxGroupSize: 0,
                minRadius: 0,
                maxRadius: 0,
            };

            if (self.filteredData.groupedColocs || self.filteredData.groupedRare) {
                const colocGroups = self.filteredData.groupedColocs
                    ? Object.values(self.filteredData.groupedColocs)
                    : [];
                const rareGroups = self.filteredData.groupedRare ? Object.values(self.filteredData.groupedRare) : [];
                const allGroups = colocGroups.concat(rareGroups);
                circleData = allGroups
                    .map(group => {
                        const traitId = self.data.trait.id;
                        // Check if this is a rare variant group (no coloc_group_id)
                        const isRareVariantGroup = group.some(entry => !entry.coloc_group_id);

                        // First try to find a study with matching trait_id. Upload rows have no trait_id,
                        // so match the upload's own row by source + gwas_upload_id instead
                        let study = self.userUpload
                            ? group.find(s => s.source === "upload" && s.gwas_upload_id === traitId)
                            : group.find(s => s.trait_id === traitId);
                        // For rare variants, if no matching trait_id found, use the first study
                        // (groups are already filtered to be related to the current trait)
                        if (!study && isRareVariantGroup && group.length > 0) {
                            study = group[0];
                        }
                        if (!study) return null;
                        study._group = group;
                        return study;
                    })
                    .filter(Boolean);

                if (circleData.length > 0) {
                    const groupSizes = circleData.map(d => d._group.length);
                    radiusInfo.minGroupSize = Math.min(...groupSizes);
                    radiusInfo.maxGroupSize = Math.max(...groupSizes);
                    radiusInfo.minRadius = 3;
                    radiusInfo.maxRadius = Math.min(radiusInfo.maxGroupSize + 2, 20);
                }
            }

            // Create a container div to hold both Canvas and SVG
            const containerDiv = d3
                .select(chartContainer)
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
            const chrBackgrounds = plotGroup
                .append("g")
                .attr("class", "chr-backgrounds")
                .style("pointer-events", "all");

            // Add chromosome labels (will be drawn on canvas)
            const chrLabels = plotGroup.append("g").attr("class", "chr-labels");

            // Pipeline SVGs plot compressed -log10(p): linear up to compression_start_lp, log-compressed above it.
            // Metadata without a scale (not yet re-rendered, or synthetic) is linear, and the old SVGs were
            // drawn capped at 300 even though their metadata max_lp wasn't.
            const yAxisMeta = self.svgs.metadata.y_axis;
            const isCompressed = yAxisMeta.scale === "log_compressed";
            const compressionStart = yAxisMeta.compression_start_lp ?? 50;
            const maxLp = Math.min(yAxisMeta.max_lp, 300);
            const compressLp = lp => {
                if (!isCompressed || lp <= compressionStart) return lp;
                return compressionStart + compressionStart * Math.log(lp / compressionStart);
            };
            const yScale = d3
                .scaleLinear()
                .domain([0, yAxisMeta.compressed_max_lp ?? maxLp])
                .range([height, 0]);
            const lpToY = lp => yScale(compressLp(lp));

            // Add Y-axis to SVG (behind Canvas)
            const yAxis = d3.axisLeft(yScale);
            if (yAxisMeta.ticks) {
                const tickLabels = new Map(yAxisMeta.ticks.map(tick => [compressLp(tick.lp), tick.lp]));
                yAxis.tickValues([...tickLabels.keys()]).tickFormat(d => tickLabels.get(d));
            } else {
                yAxis.ticks(10).tickFormat(d => d);
            }
            const yAxisGroup = plotGroup.append("g").call(yAxis);
            yAxisGroup
                .selectAll("text")
                .style("text-anchor", "end")
                .style("font-size", "12px")
                .style("fill", textColor);
            yAxisGroup.selectAll("line, path").style("stroke", textColor);
            plotGroup
                .append("text")
                .attr("transform", "rotate(-90)")
                .attr("x", -height / 2)
                .attr("y", -50)
                .style("text-anchor", "middle")
                .style("font-size", "14px")
                .style("fill", textColor)
                .text("-log10(p-value)");

            // Add reference lines to SVG (behind Canvas)
            const referenceLines = plotGroup.append("g").attr("class", "reference-lines");
            referenceLines
                .append("line")
                .attr("x1", 0)
                .attr("x2", width)
                .attr("y1", lpToY(4))
                .attr("y2", lpToY(4))
                .attr("stroke", textColor)
                .attr("opacity", 0.8)
                .attr("stroke-width", 0.6)
                .attr("stroke-dasharray", "5,5");

            referenceLines
                .append("line")
                .attr("x1", 0)
                .attr("x2", width)
                .attr("y1", lpToY(7.3))
                .attr("y2", lpToY(7.3))
                .attr("stroke", textColor)
                .attr("opacity", 0.8)
                .attr("stroke-width", 0.6);

            // Mark where the y-axis switches from linear to log-compressed
            if (isCompressed) {
                referenceLines
                    .append("line")
                    .attr("x1", 0)
                    .attr("x2", width)
                    .attr("y1", lpToY(compressionStart))
                    .attr("y2", lpToY(compressionStart))
                    .attr("stroke", textColor)
                    .attr("opacity", 0.25)
                    .attr("stroke-width", 0.5)
                    .attr("stroke-dasharray", "2,3");
            }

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
                const legendY = graphConstants.margin.top - 10;
                const legendX = graphConstants.margin.left + width - graphConstants.legend.width;

                ctx.save();
                ctx.translate(legendX, legendY);

                // Draw legend border
                ctx.strokeStyle = "#bbb";
                ctx.lineWidth = 1;
                ctx.strokeRect(-10, -10, graphConstants.legend.width, graphConstants.legend.height);

                // Get text color from graphTransformations
                const textColor = graphTransformations.graphColor();

                // Common circle
                ctx.beginPath();
                ctx.arc(0, 2, 5, 0, 2 * Math.PI);
                ctx.fillStyle = constants.colors.dataTypes.common;
                ctx.fill();
                ctx.strokeStyle = "#fff";
                ctx.lineWidth = 1;
                ctx.stroke();

                ctx.fillStyle = textColor;
                ctx.font = "12px Arial";
                ctx.textAlign = "left";
                ctx.fillText("Common", 10, 6);

                // Rare circle
                ctx.beginPath();
                ctx.arc(70, 2, 5, 0, 2 * Math.PI);
                ctx.fillStyle = constants.colors.dataTypes.rare;
                ctx.fill();
                ctx.strokeStyle = "#fff";
                ctx.stroke();

                ctx.fillStyle = textColor;
                ctx.fillText("Rare", 80, 6);

                ctx.beginPath();
                ctx.moveTo(115, 3);
                ctx.lineTo(135, 3);
                ctx.strokeStyle = "darkred";
                ctx.lineWidth = 0.8;
                ctx.setLineDash([5, 5]);
                ctx.stroke();
                ctx.setLineDash([]);

                ctx.fillStyle = textColor;
                ctx.fillText("Suggestive significance", 135, 6);

                ctx.beginPath();
                ctx.moveTo(270, 3);
                ctx.lineTo(290, 3);
                ctx.strokeStyle = "darkred";
                ctx.lineWidth = 0.8;
                ctx.stroke();

                ctx.fillStyle = textColor;
                ctx.fillText("Genome-wide significance", 295, 6);

                ctx.restore();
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

                for (const chr of self.svgs.metadata.x_axis) {
                    const xStart = (chr.pixel_start / self.svgs.metadata.svg_width) * width;
                    const xEnd = (chr.pixel_end / self.svgs.metadata.svg_width) * width;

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
                                    const i = self.svgs.metadata.x_axis.indexOf(d);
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
                                            const i = self.svgs.metadata.x_axis.indexOf(d);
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
                                            const i = self.svgs.metadata.x_axis.indexOf(d);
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

            function loadSvg(specificSvg) {
                if (!specificSvg) return;

                foreignObject.selectAll("*").remove();
                const parser = new DOMParser();
                const svgDoc = parser.parseFromString(specificSvg, "image/svg+xml");
                const importedSvg = svgDoc.documentElement;

                importedSvg.removeAttribute("width");
                importedSvg.removeAttribute("height");
                importedSvg.setAttribute("preserveAspectRatio", "xMidYMid meet");
                importedSvg.setAttribute(
                    "viewBox",
                    `0 0 ${self.svgs.metadata.svg_width} ${self.svgs.metadata.svg_height}`
                );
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
                const chrMeta = self.svgs.metadata.x_axis.find(chr => chr.CHR == self.displayFilters.chr);
                const chrSvg = self.svgs.chromosomes[`chr${self.displayFilters.chr}`];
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
                    .data(self.svgs.metadata.x_axis)
                    .join("text")
                    .transition()
                    .duration(500)
                    .attr("opacity", 0);

                chrBackgrounds.selectAll("rect").remove();
                hoveredChromosome = null;

                renderResetDisplayButton();

                const chrCircleData = circleData.filter(study => study.chr == self.displayFilters.chr);
                canvasCircles = chrCircleData.map(d => {
                    const chrMeta = self.svgs.metadata.x_axis.find(chr => chr.CHR == d.chr);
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
                loadSvg(self.svgs.full);

                const xScale = d3
                    .scaleLinear()
                    .domain([0, self.svgs.metadata.x_axis[self.svgs.metadata.x_axis.length - 1].bp_end])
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
                    .data(self.svgs.metadata.x_axis)
                    .enter()
                    .append("rect")
                    .attr("x", chr => {
                        const xStart = (chr.pixel_start / self.svgs.metadata.svg_width) * width;
                        return xStart;
                    })
                    .attr("y", 0)
                    .attr("width", chr => {
                        const xStart = (chr.pixel_start / self.svgs.metadata.svg_width) * width;
                        const xEnd = (chr.pixel_end / self.svgs.metadata.svg_width) * width;
                        return xEnd - xStart;
                    })
                    .attr("height", height)
                    .attr("fill", (_, i) => (i % 2 === 0 ? chrBgColor1 : chrBgColor2))
                    .attr("opacity", 0.5);

                self.svgs.metadata.x_axis.forEach(chr => {
                    const xPos = ((chr.pixel_start + chr.pixel_end) / 2 / self.svgs.metadata.svg_width) * width;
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
                if (self.filteredData.groupedColocs || self.filteredData.groupedRare) {
                    canvasCircles = circleData.map(d => {
                        const chrMeta = self.svgs.metadata.x_axis.find(chr => chr.CHR == d.chr);
                        const chrLength = chrMeta.bp_end - chrMeta.bp_start;
                        const bpRatio = d.bp / chrLength;
                        const x =
                            ((chrMeta.pixel_start + bpRatio * (chrMeta.pixel_end - chrMeta.pixel_start)) /
                                self.svgs.metadata.svg_width) *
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
}
