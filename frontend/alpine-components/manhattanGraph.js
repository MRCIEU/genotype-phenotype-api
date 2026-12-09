import * as d3 from "d3";
import constants from "./constants.js";

const COMPRESSION_START_LP = 50;
const LEGEND_WIDTH = 450;
const LEGEND_HEIGHT = 20;

// Deterministic 0-1 noise keyed on x, so redraws (filter changes, resizes) don't re-jitter the fake peaks
function hashNoise(x, seed) {
    const n = Math.sin(x * 12.9898 + seed * 78.233) * 43758.5453;
    return n - Math.floor(n);
}

const manhattanGraph = {
    /**
     * -log10(p) y-axis config in the same shape as the pipeline metadata's y_axis. Uses the same log
     * compression above 50 as the pipeline SVGs, so strong hits don't flatten the rest.
     */
    lpYAxis(maxLp) {
        const yAxis = { max_lp: maxLp, min_lp: 0, min_lp_pixel: 500, max_lp_pixel: 0 };
        if (maxLp > COMPRESSION_START_LP) {
            yAxis.scale = "log_compressed";
            yAxis.compression_start_lp = COMPRESSION_START_LP;
            yAxis.compressed_max_lp =
                COMPRESSION_START_LP + COMPRESSION_START_LP * Math.log(maxLp / COMPRESSION_START_LP);
            yAxis.ticks = [0, 10, 20, 30, 40, 50, 100, 200, 300].filter(lp => lp <= maxLp).map(lp => ({ lp }));
        }
        return yAxis;
    },

    // Pipeline SVGs plot compressed -log10(p): linear up to compression_start_lp, log-compressed above it.
    // Metadata without a scale (not yet re-rendered, or synthetic) is linear
    compressLp(lp, yAxisMeta) {
        const compressionStart = yAxisMeta.compression_start_lp ?? COMPRESSION_START_LP;
        if (yAxisMeta.scale !== "log_compressed" || lp <= compressionStart) return lp;
        return compressionStart + compressionStart * Math.log(lp / compressionStart);
    },

    /**
     * Draws the -log10(p) y-axis and significance reference lines into plotGroup.
     * Returns lpToY (-log10(p) to plot y) and maxLp (the highest plottable -log10(p)).
     */
    drawLpAxis(plotGroup, yAxisMeta, width, height, textColor) {
        // The old SVGs were drawn capped at 300 even though their metadata max_lp wasn't
        const isCompressed = yAxisMeta.scale === "log_compressed";
        const compressionStart = yAxisMeta.compression_start_lp ?? COMPRESSION_START_LP;
        const maxLp = Math.min(yAxisMeta.max_lp, 300);
        const yScale = d3
            .scaleLinear()
            .domain([0, yAxisMeta.compressed_max_lp ?? maxLp])
            .range([height, 0]);
        const lpToY = lp => yScale(manhattanGraph.compressLp(lp, yAxisMeta));

        // Add Y-axis to SVG (behind Canvas)
        const yAxis = d3.axisLeft(yScale);
        if (yAxisMeta.ticks) {
            const tickLabels = new Map(
                yAxisMeta.ticks.map(tick => [manhattanGraph.compressLp(tick.lp, yAxisMeta), tick.lp])
            );
            yAxis.tickValues([...tickLabels.keys()]).tickFormat(d => tickLabels.get(d));
        } else {
            yAxis.ticks(10).tickFormat(d => d);
        }
        const yAxisGroup = plotGroup.append("g").call(yAxis);
        yAxisGroup.selectAll("text").style("text-anchor", "end").style("font-size", "12px").style("fill", textColor);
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

        return { lpToY, maxLp };
    },

    /**
     * Draws the Common / Rare / significance legend on the canvas, right-aligned to `right` at height `top`.
     */
    drawLegend(ctx, right, top, textColor) {
        ctx.save();
        ctx.translate(right - LEGEND_WIDTH, top);

        // Draw legend border
        ctx.strokeStyle = "#bbb";
        ctx.lineWidth = 1;
        ctx.strokeRect(-10, -10, LEGEND_WIDTH, LEGEND_HEIGHT);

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
    },

    /**
     * Illustrative Manhattan silhouette in the pipeline SVGs' grey style, for graphs with no real GWAS SVG:
     * a low jagged floor (unless showFloor is false) plus a jittered parabolic tower whose tip sits exactly at
     * each tower's (x, lp). Returns an SVG <polygon> string spanning pxStart..pxEnd, closed along baselineY.
     */
    fakePeaksPolygon({ pxStart, pxEnd, towers, lpToY, baselineY, halfWidth, seed, showFloor = true }) {
        const inRangeTowers = towers.filter(t => Number.isFinite(t.x) && t.x >= pxStart && t.x <= pxEnd);
        const xs = [];
        for (let x = pxStart; x < pxEnd; x += 0.5) xs.push(x);
        xs.push(pxEnd);
        inRangeTowers.forEach(t => xs.push(t.x));
        xs.sort((a, b) => a - b);

        const points = xs.map(x => {
            // Noise floor stays under the suggestive line (lp 4) so it never looks like an extra hit
            let lp = showFloor ? 1 + hashNoise(x, seed) ** 2 * 2.5 : 0;
            for (const t of inRangeTowers) {
                const d = Math.abs(x - t.x) / halfWidth;
                if (d === 0) {
                    lp = Math.max(lp, t.lp);
                } else if (d < 1) {
                    lp = Math.max(lp, t.lp * (1 - d) ** 2 * (0.7 + 0.3 * hashNoise(x, seed + 1)));
                }
            }
            return `${x.toFixed(2)},${lpToY(lp).toFixed(2)}`;
        });

        return `<polygon points="${pxStart},${baselineY} ${points.join(" ")} ${pxEnd},${baselineY}" style="fill: #7F7F7F; stroke: #7F7F7F; stroke-width: 0.5;" />`;
    },

    /**
     * Fake genome-wide Manhattan SVGs ({ full, chromosomes: { chrN } }) in the pipeline SVGs' layout, for
     * genomeGraph when there are no real SVGs. peaks are [{ chr, bp, lp }]; each gets a tower whose tip sits where
     * genomeGraph draws that peak's circle.
     */
    fakeGenomeSvgs(metadata, peaks, { showFloor }) {
        const svgWidth = metadata.svg_width;
        const svgHeight = metadata.svg_height;
        const yAxisMeta = metadata.y_axis;

        // Same y mapping as drawLpAxis, so tower tips line up with the circles
        const maxLp = Math.min(yAxisMeta.max_lp, 300);
        const yDomainMax = yAxisMeta.compressed_max_lp ?? maxLp;
        const lpToY = lp => svgHeight * (1 - manhattanGraph.compressLp(lp, yAxisMeta) / yDomainMax);

        const wrapSvg = content =>
            `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${svgWidth} ${svgHeight}">${content}</svg>`;

        const fullPolygons = [];
        const chromosomes = {};
        for (const chr of metadata.x_axis) {
            const chrPeaks = peaks.filter(p => p.chr == chr.CHR);
            const chrLength = chr.bp_end - chr.bp_start;
            const peakLps = chrPeaks.map(p => Math.min(p.lp, maxLp));
            // Same x positions as genomeGraph's renderFullView and renderChromosomeView use for the circles
            fullPolygons.push(
                manhattanGraph.fakePeaksPolygon({
                    pxStart: chr.pixel_start,
                    pxEnd: chr.pixel_end,
                    towers: chrPeaks.map((p, i) => ({
                        x: chr.pixel_start + (p.bp / chrLength) * (chr.pixel_end - chr.pixel_start),
                        lp: peakLps[i],
                    })),
                    lpToY,
                    baselineY: svgHeight,
                    halfWidth: 7,
                    seed: chr.CHR,
                    showFloor,
                })
            );
            chromosomes[`chr${chr.CHR}`] = wrapSvg(
                manhattanGraph.fakePeaksPolygon({
                    pxStart: 0,
                    pxEnd: svgWidth,
                    towers: chrPeaks.map((p, i) => ({ x: (p.bp / chrLength) * svgWidth, lp: peakLps[i] })),
                    lpToY,
                    baselineY: svgHeight,
                    halfWidth: 14,
                    seed: chr.CHR,
                    showFloor,
                })
            );
        }

        return { full: wrapSvg(fullPolygons.join("")), chromosomes };
    },
};

export default manhattanGraph;
