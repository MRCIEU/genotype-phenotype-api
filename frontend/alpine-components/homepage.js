import logoLight from "../assets/images/logo.svg";
import logoDark from "../assets/images/logo-dark.svg";
import constants from "./constants";
import { compareSearchTerms } from "./searchSort.js";

export default function homepage() {
    return {
        logo: constants.darkMode ? logoDark : logoLight,
        searchText: "",
        searchOptionData: [],
        variantSearchInProgress: false,
        variantSearchResponse: null,
        gpmapMetadata: null,
        rPackageModalOpen: false,
        uploadMetadata: {
            currentlyUploading: false,
            modalOpen: false,
            postUploadModalOpen: false,
            uploadSuccess: null,
            message: "",
            guid: null,
            formData: {
                compareWithUploadGuids: "",
                studyType: "continuous",
                ancestry: "EUR",
                pValueIndex: 5,
                pValueThreshold: 0.00000005,
                pValueOptions: [
                    // 0.00015, // 1.5e-4
                    // 0.00005, // 5e-5
                    0.00001, // 1e-5
                    0.000005, // 5e-6
                    0.000001, // 1e-6
                    0.0000005, // 5e-7
                    0.0000001, // 1e-7
                    0.00000005, // 5e-8
                ],
            },
            validationErrors: {},
        },
        searchMetadata: {
            searchOpen: false,
            searchDelay: 300,
            minSearchChars: 2,
            searchTimeout: null,
        },
        /** Cap dropdown size — large lists (e.g. "diabetes") break Alpine x-for reconciliation and DOM perf. */
        maxSearchDropdownItems: 50,
        filteredItems: [],
        errorMessage: null,

        async loadHomepage() {
            try {
                const urlParams = new URLSearchParams(window.location.search);
                if (urlParams.get("showUpload") === "true") {
                    this.openModal();
                }
                const response = await fetch(constants.apiUrl + "/search/options");

                if (!response.ok) {
                    this.errorMessage = `Failed to load search options: ${response.status} ${constants.apiUrl + "/search/options"}`;
                    return;
                }

                this.searchOptionData = await response.json();
                this.searchOptionData = this.searchOptionData.search_terms;
            } catch (error) {
                console.error("Error loading data:", error);
            }
        },

        async loadGPMapMetadata() {
            try {
                const response = await fetch(constants.apiUrl + "/info/gpmap_metadata");
                this.gpmapMetadata = await response.json();
            } catch (error) {
                console.error("Error loading data:", error);
            }
        },

        async getVariantSearchResponse(variantText) {
            try {
                this.variantSearchInProgress = true;
                const response = await fetch(constants.apiUrl + "/search/variant/" + variantText);

                if (!response.ok) {
                    this.errorMessage = `Failed to load search options: ${response.status} ${constants.apiUrl + "/search/variant/" + variantText}`;
                    return;
                }

                this.variantSearchResponse = await response.json();
                this.variantSearchInProgress = false;
            } catch (error) {
                console.error("Error loading data:", error);
            }
        },

        goToItem(item) {
            if (item.type === "trait") {
                window.location.href = "trait.html?id=" + item.type_id;
            } else if (item.type === "gene") {
                window.location.href = "gene.html?id=" + item.type_id;
            }
            this.searchText = "";
            this.filteredItems = [];
        },

        openModal() {
            this.uploadMetadata.modalOpen = true;
        },

        closeModal() {
            if (!this.uploadMetadata.currentlyUploading) {
                this.uploadMetadata.modalOpen = false;
            }
        },

        closeSearch() {
            this.searchText = "";
            this.filteredItems = [];
            this.searchMetadata.searchOpen = false;
        },

        /**
         * Debounced client-side filter. Not a getter — Alpine was invoking the old getter multiple times
         * per render (x-show + x-for), resetting setTimeout and breaking reconciliation on large lists.
         */
        handleSearchInput() {
            if (this.searchMetadata.searchTimeout) {
                clearTimeout(this.searchMetadata.searchTimeout);
            }

            if (this.searchText.length < this.searchMetadata.minSearchChars) {
                this.filteredItems = [];
                this.searchMetadata.searchOpen = false;
                return;
            }

            const q = this.searchText.toLowerCase();
            this.searchMetadata.searchTimeout = setTimeout(() => {
                let next = (this.searchOptionData || [])
                    .map(item => {
                        const name = item.name?.toLowerCase() ?? "";
                        const alt = item.alt_name?.toLowerCase() ?? "";
                        const aliases = item.aliases?.toLowerCase() ?? "";
                        const isNameMatch = name.includes(q);
                        const isAliasMatch = aliases.includes(q);
                        const isAltMatch = alt.includes(q);
                        if (!isNameMatch && !isAliasMatch && !isAltMatch) return null;
                        return {
                            ...item,
                            _matchRank: isNameMatch ? 0 : isAliasMatch ? 1 : 2,
                        };
                    })
                    .filter(Boolean);
                next.sort(compareSearchTerms);
                this.filteredItems = next.slice(0, this.maxSearchDropdownItems);
                this.searchMetadata.searchOpen = this.filteredItems.length > 0;
            }, this.searchMetadata.searchDelay);
        },

        get proxyVariants() {
            let pv = (this.variantSearchResponse && this.variantSearchResponse.proxy_variants) || [];
            return pv;
        },

        get originalVariants() {
            let ov = (this.variantSearchResponse && this.variantSearchResponse.original_variants) || [];
            return ov;
        },

        get getGPMapMetadata() {
            const fallback = {
                num_common_studies: 0,
                num_rare_studies: 0,
                num_molecular_studies: 0,
                num_coloc_groups: 0,
                num_causal_variants: 0,
            };
            if (!this.gpmapMetadata) return fallback;
            return { ...fallback, ...this.gpmapMetadata };
        },

        searchVariant() {
            const query = this.searchText.trim();
            if (!query || query.length < this.searchMetadata.minSearchChars) {
                return;
            }

            const isRsid = query.toLowerCase().startsWith("rs");
            const isChrBp = /^\d+:\d+(_[ACGT]+_[ACGT]+)?$/.test(query);

            if (isRsid || isChrBp) {
                this.getVariantSearchResponse(query);
                this.filteredItems = [];
            }
        },

        doesUploadDataHaveErrors() {
            this.uploadMetadata.validationErrors = {};
            let hasErrors = false;
            const requiredFields = [
                "traitName",
                "file",
                "email",
                "sampleSize",
                "genomeBuild",
                "pValueThreshold",
                "chr",
                "bp",
                "ea",
                "oa",
                "p",
            ];

            // Check base required fields
            requiredFields.forEach(field => {
                if (!this.uploadMetadata.formData[field]) {
                    this.uploadMetadata.validationErrors[field] = true;
                    hasErrors = true;
                }
            });

            // Must match client_max_body_size in nginx.conf, otherwise the upload fails with an unhelpful error
            const maxFileSizeBytes = 1.5 * 1024 * 1024 * 1024;
            if (this.uploadMetadata.formData.file && this.uploadMetadata.formData.file.size > maxFileSizeBytes) {
                this.uploadMetadata.validationErrors.file = true;
                this.uploadMetadata.validationErrors.fileTooLarge = true;
                hasErrors = true;
            }

            // Check effect size fields - must have either beta/SE or OR/LB/UB
            const hasBetaSE = this.uploadMetadata.formData.beta && this.uploadMetadata.formData.se;
            const hasORCI =
                this.uploadMetadata.formData.or && this.uploadMetadata.formData.lb && this.uploadMetadata.formData.ub;

            if (!hasBetaSE && !hasORCI) {
                this.uploadMetadata.validationErrors.beta = true;
                this.uploadMetadata.validationErrors.se = true;
                this.uploadMetadata.validationErrors.or = true;
                this.uploadMetadata.validationErrors.lb = true;
                this.uploadMetadata.validationErrors.ub = true;
                hasErrors = true;
            }

            if (this.uploadMetadata.formData.isPublished && !this.uploadMetadata.formData.doi) {
                this.uploadMetadata.validationErrors.doi = true;
                hasErrors = true;
            }

            return hasErrors;
        },

        async uploadGWAS() {
            if (this.doesUploadDataHaveErrors()) {
                console.log("Validation errors found:", this.uploadMetadata.validationErrors);
                return;
            }

            this.uploadMetadata.currentlyUploading = true;

            const compareGuids = (this.uploadMetadata.formData.compareWithUploadGuids || "")
                .split(/[\s,]+/)
                .map(g => g.trim())
                .filter(g => g.length > 0);

            const sampleSize = this.uploadMetadata.formData.sampleSize.replace(/[,.]/g, "");

            const gwasRequest = {
                name: this.uploadMetadata.formData.traitName,
                reference_build: this.uploadMetadata.formData.genomeBuild,
                email: this.uploadMetadata.formData.email,
                variable_type: this.uploadMetadata.formData.studyType.toLowerCase(),
                is_published: !!this.uploadMetadata.formData.isPublished,
                doi: this.uploadMetadata.formData.doi,
                should_be_added: !!this.uploadMetadata.formData.shouldBeAdded,
                sample_size: sampleSize,
                ancestry: this.uploadMetadata.formData.ancestry,
                p_value_threshold: this.uploadMetadata.formData.pValueThreshold,
                ...(compareGuids.length > 0 && { compare_with_upload_guids: compareGuids }),
                column_names: {
                    CHR: this.uploadMetadata.formData.chr,
                    BP: this.uploadMetadata.formData.bp,
                    EA: this.uploadMetadata.formData.ea,
                    OA: this.uploadMetadata.formData.oa,
                    BETA: this.uploadMetadata.formData.beta,
                    SE: this.uploadMetadata.formData.se,
                    OR: this.uploadMetadata.formData.or,
                    OR_LB: this.uploadMetadata.formData.lb,
                    OR_UB: this.uploadMetadata.formData.ub,
                    P: this.uploadMetadata.formData.p,
                    EAF: this.uploadMetadata.formData.eaf,
                },
            };

            const formData = new FormData();
            formData.append("file", this.uploadMetadata.formData.file);
            formData.append("request", JSON.stringify(gwasRequest));

            try {
                const response = await fetch(constants.apiUrl + "/gwas", {
                    method: "POST",
                    body: formData,
                });

                if (!response.ok) {
                    const errorText = await response.text();
                    console.error("Upload failed:", response.status, errorText);
                    let errorDetail = null;
                    try {
                        const errorJson = JSON.parse(errorText);
                        errorDetail = errorJson.detail || errorText;
                    } catch {
                        errorDetail = errorText || null;
                    }
                    this.openPostUploadModal(false, null, response.status, errorDetail);
                } else {
                    const result = await response.json();
                    this.openPostUploadModal(true, result);
                }
            } catch (error) {
                console.error("Upload error:", error);
                this.openPostUploadModal(false);
            } finally {
                this.uploadMetadata.currentlyUploading = false;
            }
        },

        openPostUploadModal(isSuccess, result, status = null, errorDetail = null) {
            this.uploadMetadata.currentlyUploading = false;
            this.uploadMetadata.modalOpen = false;
            this.uploadMetadata.postUploadModalOpen = true;

            if (isSuccess) {
                this.uploadMetadata.uploadSuccess = true;
                this.uploadMetadata.guid = result.guid;
                this.uploadMetadata.message =
                    "An email will be sent to " +
                    this.uploadMetadata.formData.email +
                    " once the analysis has been completed.";
            } else {
                this.uploadMetadata.uploadSuccess = false;
                this.uploadMetadata.guid = null;
                if (status === 429) {
                    this.uploadMetadata.message =
                        "You already have a GWAS upload in the queue. Please wait for it to complete before uploading another.";
                } else if (errorDetail) {
                    this.uploadMetadata.message = errorDetail;
                } else {
                    this.uploadMetadata.message = "There was an error uploading your file. Please try again later.";
                }
            }
        },

        closePostUploadModal() {
            this.uploadMetadata.postUploadModalOpen = false;
            this.uploadMetadata.message = "";
            this.uploadMetadata.uploadSuccess = null;
            this.uploadMetadata.guid = null;
        },

        openRPackageModal() {
            this.rPackageModalOpen = true;
        },

        closeRPackageModal() {
            this.rPackageModalOpen = false;
        },
    };
}
