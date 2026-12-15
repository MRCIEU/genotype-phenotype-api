export class Footer extends HTMLElement {
    constructor() {
        super();
    }
    connectedCallback() {
        // A failed template fetch (offline, blocked network) can't be fixed from here, so warn rather than raise an unhandled rejection.
        // The rejection handler is the second argument so errors thrown while rendering still reach Sentry
        fetch("web-components/footer.html")
            .then(stream => stream.text())
            .then(
                text => {
                    this.innerHTML = text;
                    const yearEl = this.querySelector("#footer-year");
                    if (yearEl) {
                        yearEl.textContent = new Date().getFullYear();
                    }
                },
                error => console.warn("Could not load footer:", error)
            );
    }
}
