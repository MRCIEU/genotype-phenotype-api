export class GraphOptions extends HTMLElement {
    constructor() {
        super();
    }

    connectedCallback() {
        const showIncludeTrans = this.getAttribute("show-include-trans");
        const showPhenotype = this.getAttribute("show-phenotype");

        // A failed template fetch (offline, blocked network) can't be fixed from here, so warn rather than raise an unhandled rejection.
        // The rejection handler is the second argument so errors thrown while rendering still reach Sentry
        fetch("web-components/graph-options.html")
            .then(stream => stream.text())
            .then(
                text => {
                    this.innerHTML = text;
                    const root = this.querySelector("#graphOptions");
                    if (root) {
                        root.dataset.showIncludeTrans = showIncludeTrans !== null ? showIncludeTrans : "true";
                        root.dataset.showPhenotype = showPhenotype !== null ? showPhenotype : "true";
                    }
                },
                error => console.warn("Could not load graph options:", error)
            );
    }
}
