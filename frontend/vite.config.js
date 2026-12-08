import { resolve } from "path";
import { defineConfig } from "vite";
import { readdirSync, statSync } from "fs";
import { env } from "process";
import { sentryVitePlugin } from "@sentry/vite-plugin";

function findHtmlFiles(dir, baseDir = dir) {
    const files = {};

    try {
        const entries = readdirSync(dir);

        for (const entry of entries) {
            const fullPath = resolve(dir, entry);
            const stat = statSync(fullPath);

            if (stat.isDirectory()) {
                Object.assign(files, findHtmlFiles(fullPath, baseDir));
            } else if (entry.endsWith(".html")) {
                const relativePath = fullPath.replace(baseDir + "/", "");
                const key = relativePath.includes("/")
                    ? relativePath.replace(".html", "").replace("/", "-")
                    : entry.replace(".html", "");
                files[key] = fullPath;
            }
        }
    } catch (error) {
        console.warn(`Could not read directory ${dir}:`, error.message);
    }

    return files;
}

const htmlFiles = findHtmlFiles(import.meta.dirname);

export default defineConfig({
    css: {
        devSourcemap: true, // Enable CSS source maps
    },
    watch: {
        usePolling: true,
    },
    base: "./",
    build: {
        sourcemap: true, // Enable source maps for production
        chunkSizeWarningLimit: 1024, // kB
        rollupOptions: {
            input: htmlFiles,
        },
    },
    plugins: [
        // Uploads source maps to Sentry for readable stack traces. Only runs when SENTRY_AUTH_TOKEN is set (CI builds)
        sentryVitePlugin({
            org: "university-of-bristol-sj",
            project: "genotype-phenotype-frontend",
            authToken: env.SENTRY_AUTH_TOKEN,
            disable: !env.SENTRY_AUTH_TOKEN,
            release: {
                name: env.VITE_SENTRY_RELEASE,
                // The Docker build context excludes .git, so commits can't be read
                setCommits: false,
            },
            // Warn instead of failing the build, so a Sentry outage or bad token doesn't block deploys
            errorHandler: err => console.warn(err),
        }),
    ],
});
