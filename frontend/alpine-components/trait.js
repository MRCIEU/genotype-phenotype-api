import JSZip from "jszip";
import { stringify } from "flatted";

import graphTransformations from "./graphTransformations.js";
import manhattanGraph from "./manhattanGraph.js";
import genomeGraph from "./genomeGraph.js";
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

            // Only the request is inside the try, so a bug while processing the data isn't swallowed and reaches Sentry
            let data;
            try {
                const response = await fetch(traitUrl);
                const bodyText = await response.text();
                data = this.tryParseJson(bodyText);
                if (!response.ok) {
                    this.errorMessage = `Failed to load data: ${response.status} ${response.statusText}`;
                    return;
                }
                if (!data) {
                    this.errorMessage =
                        "Failed to load data: server did not return JSON (check API URL and that the backend is running).";
                    return;
                }
            } catch (error) {
                console.error(error);
                this.errorMessage = `Failed to load data: ${error.status} ${error.statusText}`;
                return;
            }

            this.data = data;
            await this.getSvgData(this.data.trait.id);

            document.title = "GPMap: " + (this.userUpload ? this.data.trait.name : this.data.trait.trait_name);

            this.transformDataForGraphs();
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
            // Uploads start at the loosest study p-value, so all of the upload's results (including rare results,
            // which are grouped at 1.5e-4) show on load, and the slider narrows them down
            graphTransformations.relaxStudyPValueIfNeeded(this.data.coloc_groups, this.data.rare_results, {
                force: this.userUpload,
            });
        },

        filterDataForGraphs() {
            if (!this.data) return;
            const graphOptions = Alpine.store("graphOptionStore");
            const selectedCategories = graphTransformations.selectedTraitCategories(graphOptions);

            // The study p-value applies to this trait: a group passes when the trait's own row passes, and keeps its
            // other traits even when they're weaker. Filtering row by row would drop a strong result whose partner
            // traits are all weaker, as the group is left with only one trait.
            // An upload's own rows have no trait_id, so they're matched by source + gwas_upload_id
            const isPageTraitRow = this.userUpload
                ? row => row.source === "upload" && row.gwas_upload_id === this.data.trait.id
                : row => row.trait_id === this.data.trait.id;
            const colocTraitMinP = graphTransformations.minPBySnp(this.data.coloc_groups || [], isPageTraitRow);
            const rareTraitMinP = graphTransformations.minPBySnp(this.data.rare_results || [], isPageTraitRow);

            this.filteredData.coloc_groups = (this.data.coloc_groups || []).filter(coloc => {
                let graphOptionFilters =
                    (colocTraitMinP[coloc.display_snp] ?? coloc.min_p) <= graphOptions.pValue &&
                    (graphOptions.includeTrans ? true : coloc.cis_trans !== "trans") &&
                    (isPageTraitRow(coloc) ||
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
                    categoryFilters = selectedCategories.has(coloc.trait_category) || isPageTraitRow(coloc);
                }

                return graphOptionFilters && displayFilters && categoryFilters;
            });

            this.filteredData.rare = (this.data.rare_results || []).filter(rare => {
                const graphOptionFilters =
                    (rareTraitMinP[rare.display_snp] ?? rare.min_p) <= graphOptions.pValue &&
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
            // For uploads, fit the y-axis to the upload's own rows only, as coloc_groups and rare_results also hold
            // the other studies in each group and their stronger hits would squash the upload's peaks
            const rows = this.userUpload
                ? [...(this.data?.coloc_groups ?? []), ...(this.data?.rare_results ?? [])].filter(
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
            // Set explicitly (linear, no ticks) so compression fields from the bundled metadata aren't carried over.
            // Uploads use the same log compression above 50 as the pipeline SVGs, so strong hits don't flatten the rest
            meta.y_axis = this.userUpload
                ? manhattanGraph.lpYAxis(maxLp)
                : { max_lp: maxLp, min_lp: 0, min_lp_pixel: 500, max_lp_pixel: 0 };
            return meta;
        },

        /**
         * Uploads have no pipeline Manhattan SVGs, so draw illustrative ones in the same grey style:
         * a low jagged floor plus a jittered parabolic tower whose tip sits at each of the upload's lead SNPs.
         */
        buildSyntheticManhattanSvgs(metadata) {
            // One peak per locus: the upload's own lead SNP
            const peaksBySnp = {};
            for (const c of [...(this.data?.coloc_groups ?? []), ...(this.data?.rare_results ?? [])]) {
                if (c.source !== "upload" || c.gwas_upload_id !== this.data.trait.id) continue;
                if (c.min_p == null || !(c.min_p >= 0)) continue;
                const existing = peaksBySnp[c.display_snp];
                if (!existing || c.min_p < existing.min_p) peaksBySnp[c.display_snp] = c;
            }
            const peaks = Object.values(peaksBySnp).map(p => ({ chr: p.chr, bp: p.bp, lp: -Math.log10(p.min_p) }));

            return manhattanGraph.fakeGenomeSvgs(metadata, peaks, { showFloor: true });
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

            let metaResp = null;
            let metaText = "";
            try {
                metaResp = await fetch(metadataUrl);
                metaText = await metaResp.text();
            } catch (error) {
                // Network failure: treated like missing assets below
                console.warn("Could not load Manhattan metadata:", error);
            }
            const metadata = this.tryParseJson(metaText);
            const metadataLooksValid =
                metadata &&
                typeof metadata === "object" &&
                Array.isArray(metadata.x_axis) &&
                metadata.y_axis &&
                Number.isFinite(metadata.svg_width);

            if (!metaResp?.ok || !metadataLooksValid) {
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

            let zip;
            try {
                const zipResp = await fetch(svgsUrl);
                if (!zipResp.ok) {
                    this.svgAssetsMissing = true;
                    return;
                }
                zip = await JSZip.loadAsync(await zipResp.blob());
            } catch (error) {
                // Network failure or unreadable zip: skip the real plots, as when the zip is missing
                console.warn("Could not load Manhattan SVG zip:", error);
                this.svgAssetsMissing = true;
                return;
            }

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
            if (this.userUpload) return this.data && (this.data.rare_results || []).length > 0;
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

            // As in the coloc table, an upload's own rows are matched by source + gwas_upload_id, since a compared
            // upload can share its name
            const isPageTraitRow = this.userUpload
                ? r => r.source === "upload" && r.gwas_upload_id === this.data.trait.id
                : r => r.trait_name === this.data.trait.trait_name;

            if (this.displayFilters.traitName) {
                tableData = tableData.filter(r => r.trait_name === this.displayFilters.traitName || isPageTraitRow(r));
            }

            if (this.displayFilters.gene) {
                const filterGene = this.displayFilters.gene;
                tableData = tableData.filter(
                    r => r.gene === filterGene || r.situated_gene === filterGene || isPageTraitRow(r)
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

            let circleData = [];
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
            }

            genomeGraph.draw({ container: chartContainer, svgs: self.svgs, circleData, component: self });
        },
    };
}
