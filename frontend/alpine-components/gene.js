import Alpine from "alpinejs";
import { stringify } from "flatted";
import constants from "./constants.js";
import downloads from "./downloads.js";
import graphTransformations from "./graphTransformations.js";
import manhattanGraph from "./manhattanGraph.js";
import genomeGraph from "./genomeGraph.js";
import defaultManhattanMetadata from "../assets/images/traits/gwas_metadata.json";

export default function gene() {
    return {
        data: null,
        downloadClicked: false,
        filteredData: {
            coloc_groups: null,
            groupedColocs: null,
            rare: null,
            groupedRare: null,
            associatedGenes: null,
            studies: null,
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
        svg: null,
        showTables: {
            coloc: true,
            rare: true,
            soloStudies: true,
        },
        minMbp: null,
        maxMbp: null,
        totalColocGroups: 0,
        totalRareGroups: 0,
        errorMessage: null,
        rPackageModalOpen: false,
        cisData: null,
        transData: null,
        transLoading: false,

        async loadData() {
            const geneId = new URLSearchParams(location.search).get("id");
            document.title = "GPMap: " + geneId;

            // Trans results make the response several times bigger, so they're only fetched the first time
            // "Include Trans Markers" is ticked. Both responses are kept and swapped on toggle: filtering the trans
            // rows out of the trans response doesn't give the cis view, as its trans groups bring along partner rows
            // that are cis (for other genes) or phenotypes
            this.$watch("$store.graphOptionStore.includeTrans", async includeTrans => {
                this.displayFilters.view = "full";
                this.displayFilters.chr = null;
                if (!includeTrans) {
                    if (this.cisData) this.data = this.cisData;
                    return;
                }
                if (this.transData) {
                    this.data = this.transData;
                    return;
                }
                if (this.transLoading) return;

                this.transLoading = true;
                try {
                    // Only the request is in the inner try, so a bug while processing the data reaches Sentry
                    try {
                        const response = await fetch(constants.apiUrl + "/genes/" + geneId + "?include_trans=true");
                        if (!response.ok) {
                            this.errorMessage = `Failed to load trans results for gene: ${geneId}. Please try again later.`;
                            return;
                        }
                        this.data = await response.json();
                    } catch (error) {
                        console.error("Error loading trans data:", error);
                        return;
                    }
                    this.transformDataForGraphs();
                    this.transData = this.data;
                    // Unticked again while the trans results were loading
                    if (!Alpine.store("graphOptionStore").includeTrans) this.data = this.cisData;
                } finally {
                    this.transLoading = false;
                }
            });

            // Only the request is inside the try, so a bug while processing the data isn't swallowed and reaches Sentry
            try {
                const response = await fetch(constants.apiUrl + "/genes/" + geneId + "?include_trans=false");
                if (!response.ok) {
                    this.errorMessage = `Failed to load gene: ${geneId}. Please try again later.`;
                    console.log(this.errorMessage);
                    return;
                }
                this.data = await response.json();
            } catch (error) {
                console.error("Error loading data:", error);
                return;
            }

            this.transformDataForGraphs();
            this.cisData = this.data;
        },

        transformDataForGraphs() {
            this.data.gene.minMbp = this.data.gene.start / 1000000;
            this.data.gene.maxMbp = this.data.gene.stop / 1000000;

            this.data.coloc_groups = this.data.coloc_groups.map(coloc => {
                const variantType = this.data.variants.find(variant => variant.SNP === coloc.display_snp);
                return {
                    ...coloc,
                    type: "coloc",
                    mbp: coloc.bp / 1000000,
                    variantType: variantType ? variantType.Consequence.split(",")[0] : null,
                };
            });
            this.data.coloc_groups = graphTransformations.addColorForSNPs(this.data.coloc_groups);

            this.data.rare_results = this.data.rare_results.map(rareResult => {
                const variantType = this.data.variants.find(variant => variant.SNP === rareResult.display_snp);
                return {
                    ...rareResult,
                    type: "rare",
                    mbp: rareResult.bp / 1000000,
                    variantType: variantType ? variantType.Consequence.split(",")[0] : null,
                };
            });
            this.data.rare_results = graphTransformations.addColorForSNPs(this.data.rare_results);

            this.data.study_extractions = this.data.study_extractions.map(study => ({
                ...study,
                mbp: study.bp / 1000000,
            }));

            this.data.gene.genes_in_region = this.data.gene.genes_in_region.map(gene => ({
                ...gene,
                minMbp: gene.start / 1000000,
                maxMbp: gene.stop / 1000000,
                focus: gene.gene === this.data.gene.gene,
            }));

            this.data.study_extractions = this.data.study_extractions.map(study => ({
                ...study,
                mbp: study.bp / 1000000,
            }));
            graphTransformations.relaxStudyPValueIfNeeded(this.data.coloc_groups, this.data.rare_results);
        },

        filterDataForGraphs() {
            if (!this.data) return;
            const graphOptions = Alpine.store("graphOptionStore");
            const selectedCategories = graphTransformations.selectedTraitCategories(graphOptions);

            // The study p-value applies to the gene of interest: a group passes when the lowest p among its rows
            // for this gene (as gene or situated gene) passes, and keeps its other traits even when they're weaker.
            // Filtering row by row would drop e.g. a strong pQTL whose partner traits are all weaker, as the group
            // is left with only one trait. Groups without a row for this gene keep the row-by-row filter
            const isGeneOfInterest = row => this.isGeneOfInterest(row);
            const colocGeneMinP = graphTransformations.minPBySnp(this.data.coloc_groups, isGeneOfInterest);
            const rareGeneMinP = graphTransformations.minPBySnp(this.data.rare_results, isGeneOfInterest);
            // Only the zoomed-in chromosome when one is selected in the trans genome view (as on the trait page)
            const inDisplayedChr = row => this.displayFilters.chr === null || row.chr == this.displayFilters.chr;

            this.filteredData.coloc_groups = this.data.coloc_groups.filter(coloc => {
                let graphOptionFilters =
                    (colocGeneMinP[coloc.display_snp] ?? coloc.min_p) <= graphOptions.pValue &&
                    (graphOptions.includeTrans ? true : coloc.cis_trans !== "trans") &&
                    (graphOptions.traitType === "all"
                        ? true
                        : graphOptions.traitType === "molecular"
                          ? coloc.data_type !== "Phenotype"
                          : graphOptions.traitType === "Phenotype"
                            ? coloc.data_type === "Phenotype"
                            : true);

                let categoryFilters = true;
                if (selectedCategories.size > 0) {
                    categoryFilters =
                        selectedCategories.has(coloc.trait_category) || coloc.gene_id === this.data.gene.id;
                }

                return graphOptionFilters && categoryFilters && inDisplayedChr(coloc);
            });

            this.filteredData.rare = this.data.rare_results.filter(rare => {
                let graphOptionFilters = (rareGeneMinP[rare.display_snp] ?? rare.min_p) <= graphOptions.pValue;
                return graphOptionFilters && inDisplayedChr(rare);
            });

            this.filteredData.studies = this.data.study_extractions.filter(study => {
                let graphOptionFilters =
                    study.min_p <= graphOptions.pValue &&
                    (graphOptions.includeTrans ? true : study.cis_trans !== "trans") &&
                    (graphOptions.onlyMolecularTraits ? study.data_type !== "Phenotype" : true);

                if (selectedCategories.size > 0) {
                    graphOptionFilters = graphOptionFilters && selectedCategories.has(study.trait_category);
                }

                return graphOptionFilters;
            });

            // Then, organise data for graphs, once filtering is done
            this.filteredData.studies.sort((a, b) => a.mbp - b.mbp);
            this.minMbp = Math.min(
                ...this.filteredData.coloc_groups.map(d => d.mbp),
                ...this.filteredData.rare.map(d => d.mbp),
                this.data.gene.minMbp
            );
            this.maxMbp = Math.max(
                ...this.filteredData.coloc_groups.map(d => d.mbp),
                ...this.filteredData.rare.map(d => d.mbp),
                this.data.gene.maxMbp
            );

            this.filteredData.groupedRare = graphTransformations.groupBySnp(
                this.filteredData.rare,
                "situated_gene",
                this.data.gene.situated_gene_id,
                this.displayFilters
            );
            this.filteredData.groupedColocs = graphTransformations.groupBySnp(
                this.filteredData.coloc_groups,
                "gene",
                this.data.gene.id,
                this.displayFilters
            );
            this.filteredData.groupedResults = { ...this.filteredData.groupedColocs, ...this.filteredData.groupedRare };

            const allGroupedEntries = Object.values(this.filteredData.groupedResults).flat();
            this.filteredData.associatedGenes = Object.groupBy(allGroupedEntries, ({ gene }) => gene);
            delete this.filteredData.associatedGenes[null];
            delete this.filteredData.associatedGenes["NA"];
            delete this.filteredData.associatedGenes[this.data.gene.gene];

            this.filteredData.studies = [];
            const dropdownColocs = graphTransformations.groupBySnp(
                this.filteredData.coloc_groups,
                "gene",
                this.data.gene.id,
                {}
            );
            const dropdownRare = graphTransformations.groupBySnp(
                this.filteredData.rare,
                "situated_gene",
                this.data.gene.situated_gene_id,
                {}
            );
            this.totalColocGroups = Object.keys(dropdownColocs).length;
            this.totalRareGroups = Object.keys(dropdownRare).length;
            this.traitSearch.orderedTraits = graphTransformations.getOrderedTraits(
                { ...dropdownColocs, ...dropdownRare },
                { excludeGene: this.data.gene.gene }
            );
        },

        isGeneOfInterest(row) {
            return row.gene_id === this.data.gene.id || row.situated_gene_id === this.data.gene.id;
        },

        get geneName() {
            return new URLSearchParams(location.search).get("id");
        },

        get filteredColocDataExist() {
            if (!this.data) return false;
            this.filterDataForGraphs();
            return this.filteredData.coloc_groups && this.filteredData.coloc_groups.length > 0;
        },

        get genePleiotropy() {
            return graphTransformations.pleiotropyText(this.data && this.data.gene);
        },

        get genomicRange() {
            return this.data ? `${this.data.gene.chr}:${this.data.gene.start}-${this.data.gene.stop}` : "...";
        },

        get ldBlockId() {
            return this.data?.coloc_groups?.[0]?.ld_block_id ?? null;
        },

        getTraitsToFilterBy() {
            return graphTransformations.buildFilterDropdownItems(this.traitSearch.orderedTraits, this.traitSearch.text);
        },

        removeDisplayFilters() {
            this.downloadClicked = false;
            this.displayFilters = {
                view: "full",
                chr: null,
                traitName: null,
                candidateSnp: null,
                gene: null,
            };
            this.traitSearch.text = "";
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
        },

        openRPackageModal() {
            this.rPackageModalOpen = true;
        },

        closeRPackageModal() {
            this.rPackageModalOpen = false;
        },

        async downloadData() {
            this.downloadClicked = true;
            const geneId = new URLSearchParams(location.search).get("id");
            await downloads.downloadGeneData(geneId);
        },

        getColocTableGroupEntries() {
            if (!this.data || !this.data.coloc_groups || this.data.coloc_groups.length === 0) {
                return [];
            }

            let entries = Object.entries(this.filteredData.groupedColocs);
            const pageGene = this.data.gene.gene;

            if (this.displayFilters.traitName) {
                entries = entries
                    .map(([snp, rows]) => [
                        snp,
                        rows.filter(
                            r =>
                                r.trait_name === this.displayFilters.traitName ||
                                r.gene === pageGene ||
                                r.situated_gene === pageGene
                        ),
                    ])
                    .filter(([_, rows]) => rows.length > 0);
            }

            if (this.displayFilters.gene) {
                const filterGene = this.displayFilters.gene;
                entries = entries
                    .map(([snp, rows]) => [
                        snp,
                        rows.filter(
                            r =>
                                r.gene === filterGene ||
                                r.situated_gene === filterGene ||
                                r.gene === pageGene ||
                                r.situated_gene === pageGene
                        ),
                    ])
                    .filter(([_, rows]) => rows.length > 0);
            }

            if (this.displayFilters.candidateSnp) {
                entries = entries.filter(([snp]) => snp === this.displayFilters.candidateSnp);
            }

            return entries;
        },

        get getDataForColocTable() {
            const entries = this.getColocTableGroupEntries();
            return stringify(Object.fromEntries(entries.slice(0, constants.maxResultTableGroups)));
        },

        get colocTableTruncated() {
            return this.getColocTableGroupEntries().length > constants.maxResultTableGroups;
        },

        getRareTableGroupEntries() {
            if (!this.filteredData.rare || this.filteredData.rare.length === 0) {
                return [];
            }

            let entries = Object.entries(this.filteredData.groupedRare);
            const pageGene = this.data.gene.gene;

            if (this.displayFilters.traitName) {
                entries = entries
                    .map(([snp, rows]) => [
                        snp,
                        rows.filter(
                            r =>
                                r.trait_name === this.displayFilters.traitName ||
                                r.gene === pageGene ||
                                r.situated_gene === pageGene
                        ),
                    ])
                    .filter(([_, rows]) => rows.length > 0);
            }

            if (this.displayFilters.gene) {
                const filterGene = this.displayFilters.gene;
                entries = entries
                    .map(([snp, rows]) => [
                        snp,
                        rows.filter(
                            r =>
                                r.gene === filterGene ||
                                r.situated_gene === filterGene ||
                                r.gene === pageGene ||
                                r.situated_gene === pageGene
                        ),
                    ])
                    .filter(([_, rows]) => rows.length > 0);
            }

            if (this.displayFilters.candidateSnp) {
                entries = entries.filter(([snp]) => snp === this.displayFilters.candidateSnp);
            }

            return entries;
        },

        get getDataForRareTable() {
            const entries = this.getRareTableGroupEntries();
            return stringify(Object.fromEntries(entries.slice(0, constants.maxResultTableGroups)));
        },

        get rareTableTruncated() {
            return this.getRareTableGroupEntries().length > constants.maxResultTableGroups;
        },

        initColocByPositionGraph() {
            this.filterDataForGraphs();
            const chartContainer = document.getElementById("coloc-by-position-chart");
            graphTransformations.initGraph(chartContainer, this.data, this.errorMessage, () =>
                this.getColocByPositionGraph()
            );
        },

        getColocByPositionGraph() {
            if (!Alpine.store("graphOptionStore").includeTrans) {
                graphTransformations.colocByPositionGraph.bind(this)();
            } else if (!this.transData) {
                document.getElementById("coloc-by-position-chart").innerHTML =
                    '<progress class="progress is-large is-info" max="100">60%</progress>';
            } else {
                this.getGeneGenomeGraph();
            }
        },

        /**
         * Trans view: the trait page's 22-chromosome layout, with fake peaks under the common circles and the gene
         * itself highlighted.
         */
        getGeneGenomeGraph() {
            const chartContainer = document.getElementById("coloc-by-position-chart");
            chartContainer.innerHTML = "";

            const metadata = structuredClone(defaultManhattanMetadata);

            // One circle per group, at the lowest p of the gene's own rows (as gene or situated gene), falling back
            // to the group's lowest p - the same rule as the cis view and the p-value filter
            const groups = [
                ...Object.values(this.filteredData.groupedColocs),
                ...Object.values(this.filteredData.groupedRare),
            ];
            const circleData = groups
                .map(group => {
                    const ownRows = group.filter(row => this.isGeneOfInterest(row));
                    const pRows = (ownRows.length > 0 ? ownRows : group).filter(row => row.min_p != null);
                    return {
                        ...(ownRows[0] ?? group[0]),
                        min_p: Math.min(...pRows.map(row => row.min_p)),
                        _group: group,
                    };
                })
                // genomeGraph only lays out the chromosomes in the metadata (1-22)
                .filter(circle => metadata.x_axis.some(chr => chr.CHR == circle.chr));

            // p = 0 gives Infinity, which caps the axis at 300
            const highestLp = Math.max(0, ...circleData.map(circle => -Math.log10(circle.min_p)));
            metadata.y_axis = manhattanGraph.lpYAxis(Math.min(Math.max(Math.ceil(highestLp * 1.05), 10), 300));

            // Only common (coloc) circles get a fake peak, and no noise floor, as in the cis view
            const peaks = circleData
                .filter(circle => circle.coloc_group_id)
                .map(circle => ({ chr: circle.chr, bp: circle.bp, lp: -Math.log10(circle.min_p) }));

            genomeGraph.draw({
                container: chartContainer,
                svgs: { metadata, ...manhattanGraph.fakeGenomeSvgs(metadata, peaks, { showFloor: false }) },
                circleData,
                component: this,
                highlightRegion: {
                    chr: this.data.gene.chr,
                    start: this.data.gene.start,
                    stop: this.data.gene.stop,
                    label: this.data.gene.gene,
                },
            });
        },
    };
}
