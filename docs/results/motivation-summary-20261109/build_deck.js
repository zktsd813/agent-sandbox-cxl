// Build motivation-summary-20261109.pptx (English) from chart-data.json, in the plain style of the
// lab's 2026-10-28 deck: 4:3, white, bold title with an orange rule, two short bullets and one
// chart per slide, numbered section dividers. Calibri throughout; every bar has a black outline.
//
//   python3 docs/results/motivation-summary-20261109/build_data.py
//   NODE_PATH=<dir with pptxgenjs@3.12.0> APPLY_THEME=<pptx skill>/scripts/apply_theme.js \
//     node docs/results/motivation-summary-20261109/build_deck.js
//
// Every chart is a native PowerPoint chart. Numbers come from chart-data.json (built from the
// repo's result files) or are quoted from the docs named on each slide's source line.
const fs = require("fs");
const path = require("path");
const pptxgen = require("pptxgenjs");

const DIR = __dirname;
const D = JSON.parse(fs.readFileSync(path.join(DIR, "chart-data.json"), "utf8"));
// Section 5 (image-grouped placement, computed): numbers and their sources.
const IP = JSON.parse(fs.readFileSync(path.join(DIR, "image-placement-data.json"), "utf8"));
const OUT = path.join(DIR, "motivation-summary-20261109.pptx");

// Office default palette, the same as the example deck's theme; Calibri for headings and body.
const THEME = {
	name: "Office",
	headFontFace: "Calibri",
	bodyFontFace: "Calibri",
	colors: {
		dk1: "000000", lt1: "FFFFFF", dk2: "44546A", lt2: "E7E6E6",
		accent1: "4472C4", accent2: "ED7D31", accent3: "A5A5A5", accent4: "FFC000",
		accent5: "5B9BD5", accent6: "70AD47", hlink: "0563C1", folHlink: "954F72",
	},
};
const BLUE = "4472C4", ORANGE = "ED7D31", GRAY = "A5A5A5", GOLD = "FFC000", SKY = "5B9BD5", GREEN = "70AD47";
const NAVY = "2F5597", DEEP = "1F3864", LIGHT_BLUE = "DEEBF7";
const TEXT = "000000", MUTED = "595959", FAINT = "898989";
const CNCS = "cross-node context switch";

const pres = new pptxgen();
pres.layout = "LAYOUT_4x3"; // 10 x 7.5 in, like the example
pres.title = "CXL cross-node context switch: motivation experiments";
pres.subject = "Agentic RL sandbox motivation experiments, 2026-10-14 to 11-09";
pres.author = "agent-sandbox-cxl";
pres.theme = { headFontFace: THEME.headFontFace, bodyFontFace: THEME.bodyFontFace };
const C = pres.SchemeColor;

// ---------------------------------------------------------------- layouts (geometry from the example)
const X = 0.6875, W = 8.625;
pres.defineSlideMaster({ title: "TITLE", background: { color: "FFFFFF" }, objects: [] });
pres.defineSlideMaster({
	title: "SECTION",
	background: { color: "FFFFFF" },
	objects: [
		{ placeholder: { options: { name: "title", type: "title", x: X, y: 1.4, w: W, h: 2.35, fontSize: 40, bold: true, color: C.text1, align: "center", valign: "bottom", margin: 0 }, text: "" } },
		{ placeholder: { options: { name: "body", type: "body", x: X, y: 4.0, w: W, h: 1.3, fontSize: 24, color: C.text1, align: "center", valign: "top", margin: 0 }, text: "" } },
	],
	slideNumber: { x: 7.0625, y: 6.95, w: 2.25, h: 0.4, fontSize: 12, color: FAINT, align: "right" },
});
pres.defineSlideMaster({
	title: "CONTENT",
	background: { color: "FFFFFF" },
	objects: [
		{ placeholder: { options: { name: "title", type: "title", x: X, y: 0.4, w: W, h: 1.3, fontSize: 36, bold: true, color: C.text1, align: "left", valign: "middle", margin: 0 }, text: "" } },
		{ line: { x: X, y: 1.736, w: W, h: 0, line: { color: ORANGE, width: 3 } } },
		{ placeholder: { options: { name: "source", type: "body", x: X, y: 6.95, w: 6.3, h: 0.4, fontSize: 10, color: FAINT, valign: "middle", margin: 0 }, text: "" } },
	],
	slideNumber: { x: 7.0625, y: 6.95, w: 2.25, h: 0.4, fontSize: 12, color: FAINT, align: "right" },
});

// ---------------------------------------------------------------- helpers
let SECTION = "";
function section(title) { SECTION = title; pres.addSection({ title }); }

// "text with **bold** parts" -> runs
function runs(str, opts = {}) {
	return str.split(/(\*\*[^*]+\*\*)/).filter(Boolean).map((p) =>
		p.startsWith("**") ? { text: p.slice(2, -2), options: Object.assign({}, opts, { bold: true }) } : { text: p, options: Object.assign({}, opts) });
}
// paragraphs: [{ t, p (paragraph options), r (run options) }]
function paras(items) {
	const out = [];
	items.forEach((it, i) => {
		const rs = runs(it.t, it.r || {});
		Object.assign(rs[0].options, it.p || {});
		if (i < items.length - 1) rs[rs.length - 1].options.breakLine = true;
		out.push(...rs);
	});
	return out;
}
function bullets(slide, items, { y = 1.95, h = 1.05, size = 20 } = {}) {
	slide.addText(paras(items.map((t) => ({ t, p: { bullet: { indent: 18 }, paraSpaceBefore: 4 } }))), {
		x: X, y, w: W, h, fontSize: size, color: TEXT, valign: "top", margin: [0, 2, 0, 2], isTextBox: true, objectName: "bullets",
	});
}
function content(title, items, source) {
	const s = pres.addSlide({ masterName: "CONTENT", sectionTitle: SECTION });
	s.addText(title, { placeholder: "title" });
	if (items) bullets(s, items);
	if (source) s.addText(source, { placeholder: "source", bullet: false });
	return s;
}
function divider(num, question, answer) {
	section(`${num}. ${question}`);
	const s = pres.addSlide({ masterName: "SECTION", sectionTitle: SECTION });
	s.addText(`${num}. ${question}`, { placeholder: "title" });
	s.addText(`→ ${answer}`, { placeholder: "body", bullet: false });
}
// One centered chart under the bullets. Both axes are titled; bars carry their values and a
// black outline.
const CHART = { x: 1.2, y: 3.1, w: 7.6, h: 3.75 };
function base(extra) {
	return Object.assign({}, CHART, {
		dataBorder: { pt: 1, color: "000000" },
		catAxisLabelColor: "262626", valAxisLabelColor: "404040",
		catAxisLabelFontSize: 13, valAxisLabelFontSize: 12,
		catAxisLabelFontFace: "+mn-lt", valAxisLabelFontFace: "+mn-lt",
		valGridLine: { color: "D9D9D9", size: 0.75 }, catGridLine: { style: "none" },
		catAxisLineShow: true, catAxisLineColor: "7F7F7F", valAxisLineShow: true, valAxisLineColor: "7F7F7F",
		valAxisLabelFormatCode: "0",
		dataLabelColor: "262626", dataLabelFontSize: 12, dataLabelFontFace: "+mn-lt", dataLabelFontBold: true,
		legendFontFace: "+mn-lt", legendFontSize: 13, legendColor: "262626",
		showCatAxisTitle: true, showValAxisTitle: true,
		catAxisTitleFontFace: "+mn-lt", catAxisTitleFontSize: 14, catAxisTitleColor: TEXT,
		valAxisTitleFontFace: "+mn-lt", valAxisTitleFontSize: 14, valAxisTitleColor: TEXT,
		showLegend: false, showTitle: false,
		barDir: "col", barGapWidthPct: 60, showValue: true, dataLabelPosition: "outEnd",
	}, extra);
}
const UTIL = { catAxisTitle: "Node utilization" };
const PCT = '0"%"';
const KEY = `Fast ${CNCS}es remove most imbalance wait, but commands get only about 6% faster.`;
function keyBox(s) {
	s.addText(KEY, { shape: pres.shapes.RECTANGLE, x: X, y: 1.95, w: W, h: 0.95, fill: { color: LIGHT_BLUE }, line: { color: BLUE, width: 1 }, fontSize: 20, bold: true, color: TEXT, align: "center", valign: "middle", margin: [6, 10, 6, 10], objectName: "key message" });
}

// ================================================================= title
section("Introduction");
{
	const s = pres.addSlide({ masterName: "TITLE", sectionTitle: SECTION });
	s.addText("Agentic RL sandbox experiments", { x: X, y: 0.75, w: W, h: 0.6, fontSize: 22, bold: true, color: TEXT, align: "center", valign: "middle", margin: 0, isTextBox: true });
	s.addText([
		{ text: `Does a CXL ${CNCS} pay off?`, options: { breakLine: true } },
		{ text: "Motivation experiments, Oct 14 – Nov 9", options: { fontSize: 24 } },
	], { shape: pres.shapes.RECTANGLE, x: 0, y: 1.94, w: 10, h: 1.8, fill: { color: ORANGE }, line: { color: ORANGE }, fontSize: 30, bold: true, color: "FFFFFF", align: "center", valign: "middle", margin: 0, objectName: "title band" });
	s.addText("November 9, 2026", { x: X, y: 4.3, w: W, h: 0.5, fontSize: 18, bold: true, color: TEXT, align: "center", valign: "middle", margin: 0, isTextBox: true });
}

// ================================================================= summary
{
	const s = content("Summary", null, "Sources are on each slide");
	keyBox(s);
	s.addText(paras([
		"1. Contention occurs, even with balanced placement",
		`2. Fast ${CNCS}es remove only the imbalance wait`,
		"3. But commands get only about 6% faster",
		"4. No other opportunity: the CXL tax is larger than the gain",
		"5. New case: grouping by image, where big groups need the switch",
		"6. Sharing the page cache across nodes needs stale-tolerant lookups",
	].map((t) => ({ t, p: { bullet: false, paraSpaceBefore: 10 } }))), { x: X, y: 3.2, w: W, h: 3.5, fontSize: 20, color: TEXT, valign: "top", margin: [0, 2, 0, 2], isTextBox: true, objectName: "sections" });
}

// ================================================================= 1. contention occurs
divider(1, "Does CPU contention occur?", "Yes, even with balanced placement");
{
	const d = D.placement_bursts;
	const s = content("Bursts are unknown at placement time", [
		`${Math.round(100 * d.traces_with_8core_burst[0] / d.traces_with_8core_burst[1])}% of sandboxes burst to 8+ cores at some point`,
		`${100 - d.share_pct[0]}% of those burst only after a quarter of their life`,
	], "Docker profile, 264 traces | pool-mover-20261105 §4");
	s.addChart(pres.charts.BAR, [{ name: "Sandboxes", labels: ["0–25%", "25–50%", "50–100%"], values: d.share_pct }], base({
		catAxisTitle: "% of sandbox lifetime",
		valAxisTitle: "Bursting sandboxes (%)",
		chartColors: [BLUE, ORANGE, GOLD], dataLabelFormatCode: PCT, valAxisMinVal: 0, valAxisMaxVal: 80, valAxisMajorUnit: 20,
	}));
}
{
	const d = D.one_node_full;
	const s = content("Balancing still overloads one node", [
		"Two 15-core nodes; sandboxes placed by count",
		`While one node is full, the other has ~${d.idle_cores_other_node_p50} idle cores`,
	], "Docker, 2 × 15 cores; load chosen to create contention | pool-mover-20261105 §2, §6");
	s.addChart(pres.charts.BAR, [{ name: "Share", labels: d.labels, values: d.wait_share_pct }], base(Object.assign({}, UTIL, {
		valAxisTitle: "Wait with only one node full (%)",
		chartColors: [SKY, BLUE, NAVY, DEEP], dataLabelFormatCode: PCT, valAxisMinVal: 0, valAxisMaxVal: 100, valAxisMajorUnit: 25,
	})));
}

// ================================================================= 2. moves remove that wait
divider(2, `Do ${CNCS}es remove the wait?`, "Only the imbalance part, and only if fast");
{
	const d = D.wait_parts_83;
	const s = content("Moves only remove imbalance wait", [
		`At 83% load, 60 ms moves cut wait ${Math.round(d.cut_60ms_pct)}%; 5 s moves ${Math.round(d.cut_5s_pct)}%`,
		"The rest is all-busy wait: even one merged node keeps it",
	], "Docker, 2 × 15 cores, 83% load; split vs. one merged node (approx.) | pool-mover-20261105 §5.2");
	const rev = (a) => a.slice().reverse();
	s.addChart(pres.charts.BAR, [
		{ name: "All-busy wait", labels: rev(d.labels), values: rev(d.all_busy) },
		{ name: "Imbalance wait", labels: rev(d.labels), values: rev(d.imbalance) },
	], base({
		barDir: "bar", barGrouping: "stacked", dataLabelPosition: "ctr", barGapWidthPct: 50,
		catAxisTitle: "Policy", valAxisTitle: "Sandboxes waiting on average",
		chartColors: [BLUE, ORANGE], dataLabelFormatCode: "0.00", valAxisMinVal: 0, valAxisMaxVal: 6, valAxisMajorUnit: 1,
		catAxisLabelColor: TEXT, showLegend: true, legendPos: "t",
	}));
}

// ================================================================= 3. commands barely speed up
divider(3, "Do commands get faster?", "Only about 6%");
{
	const d = D.slowdown_parts;
	const s = content("Slowdown comes when all cores are busy", [
		`At ${d.labels[1]} load, all 30 cores are busy ${Math.round(d.merged_full_pct[1])}% of the time`,
		"Then no node has idle cores, so moving cannot help",
	], "Docker, 2 × 15 cores, CPU-weighted; split vs. one merged node (approx.) | pool-mover-20261105 §5.2");
	s.addChart(pres.charts.BAR, [
		{ name: "Alone", labels: d.labels, values: d.alone },
		{ name: "Lower clock", labels: d.labels, values: d.clock },
		{ name: "All 30 cores busy", labels: d.labels, values: d.load_wait },
		{ name: "One node busy, other idle", labels: d.labels, values: d.imbalance },
	], base(Object.assign({}, UTIL, {
		barGrouping: "stacked", dataLabelPosition: "ctr", dataLabelFontSize: 11,
		valAxisTitle: "Command slowdown vs. alone (×)",
		chartColors: ["D9D9D9", GOLD, BLUE, ORANGE], dataLabelFormatCode: "0.00", valAxisMinVal: 0, valAxisMaxVal: 4.5, valAxisMajorUnit: 1, valAxisLabelFormatCode: "0.0", barGapWidthPct: 70,
		showLegend: true, legendPos: "t",
	})));
}
{
	const d = D.slowdown;
	const s = content("Moves match one merged node", [
		`60 ms moves cut slowdown ${Math.min(...d.move_cut_pct.map(Math.round))}–${Math.max(...d.move_cut_pct.map(Math.round))}%`,
		`One merged node, the upper bound, cuts ${Math.min(...d.merged_cut_pct.map(Math.round))}–${Math.max(...d.merged_cut_pct.map(Math.round))}%`,
	], "Docker, 2 × 15 cores on one socket, CPU-weighted | pool-mover-20261105 §3, §5.2");
	s.addChart(pres.charts.BAR, [
		{ name: "Balanced placement", labels: d.labels, values: d.balanced },
		{ name: "60 ms moves", labels: d.labels, values: d.move_60ms },
		{ name: "One merged node", labels: d.labels, values: d.merged },
	], base(Object.assign({}, UTIL, {
		valAxisTitle: "Command slowdown vs. alone (×)",
		chartColors: [GRAY, GREEN, SKY], dataLabelFormatCode: "0.00", dataLabelFontSize: 11, valAxisMinVal: 0, valAxisMaxVal: 3, valAxisMajorUnit: 0.5, valAxisLabelFormatCode: "0.0", barGapWidthPct: 50,
		showLegend: true, legendPos: "t",
	})));
}

// ================================================================= 4. no other opportunity
divider(4, "Any other opportunity?", "No");
{
	const d = D.cxl_tax;
	const s = content("The CXL tax exceeds the gain", [
		`A ${CNCS} needs CXL memory: the tax is always paid`,
		`Median tax +${Math.round(d.all_p50_pct)}% overall, +${d.wide_tax_p50_pct}% for 8+-core sandboxes`,
	], `Docker, ${d.pairs} trace pairs, 1 run, low clock | numa-immediate-20261014; cap-sweep §8.5; pool-mover §3`);
	s.addChart(pres.charts.BAR, [{ name: "Tool time", labels: ["CXL tax", "60 ms moves"], values: [d.wide_tax_p50_pct, -d.wide_move_gain_pct] }], base({
		catAxisTitle: "8+-core sandboxes",
		valAxisTitle: "Change in tool time (%)",
		chartColors: [ORANGE, GREEN], dataLabelFormatCode: '"+"0"%";"−"0"%"', valAxisMinVal: -10, valAxisMaxVal: 20, valAxisMajorUnit: 5,
		catAxisLabelPos: "low", barGapWidthPct: 110,
	}));
}
{
	const d = D.system_rise;
	const r = (name) => d.ratio[d.labels.indexOf(name)];
	const s = content("System costs rise; commands barely slow", [
		`6× more VMs: block latency ×${Math.round(r("Block I/O latency"))}, lock waits ×${Math.round(r("Host lock wait"))}, VMM wake-up ×${Math.round(r("VMM wake-up wait"))}`,
		`Commands slow only ×${r("Command time").toFixed(2)}: guests do not wait on these paths`,
	], "microVM, one 32-core kernel, 32 → 192 VMs, LLM ×0.25 | microvm-system-20261106");
	s.addChart(pres.charts.BAR, [{ name: "192 ÷ 32 VMs", labels: d.labels.slice().reverse(), values: d.ratio.slice().reverse() }], base({
		barDir: "bar", barGapWidthPct: 40, chartColors: [GREEN, BLUE, ORANGE, ORANGE, ORANGE, ORANGE].slice(0, d.labels.length),
		catAxisTitle: "Metric", valAxisTitle: "192 VMs ÷ 32 VMs (×, log scale)",
		valAxisLogScaleBase: 10, valAxisMinVal: 1, valAxisMaxVal: 100, dataLabelFormatCode: '"×"0.##', catAxisLabelColor: TEXT,
	}));
}
{
	const d = D.gpu_share;
	const s = content("GPU work needs its cores constantly", [
		"Each GPU keeps about one core busy at all times (CUDA spin-wait)",
		`Taking those cores slows decoding ${Math.round(100 * (d.vllm_b16[1] - 1))}–${Math.round(100 * (d.vllm_b320[2] - 1))}%`,
	], "A6000 × 2; replayed real sandbox commands slowed vLLM 4% | branch gpu-harvest-a6000-results §3, §5.3, §5.5");
	s.addChart(pres.charts.BAR, [{ name: "GPU workers", labels: d.phase_labels, values: d.worker_cores }], base({
		x: 0.45, w: 4.45, chartColors: [BLUE, BLUE, BLUE, GRAY], dataLabelFormatCode: "0.0", barGapWidthPct: 60,
		catAxisTitle: "Training phase (2 GPUs)", valAxisTitle: "CPU used by GPU workers (cores)",
		valAxisMinVal: 0, valAxisMaxVal: 6, valAxisMajorUnit: 2, catAxisLabelFontSize: 12,
	}));
	s.addChart(pres.charts.BAR, [
		{ name: "Batch 320", labels: d.loop_labels, values: d.vllm_b320 },
		{ name: "Batch 16", labels: d.loop_labels, values: d.vllm_b16 },
	], base({
		x: 5.1, w: 4.45, chartColors: [ORANGE, GOLD], dataLabelFormatCode: "0.00", dataLabelFontSize: 11, barGapWidthPct: 60,
		catAxisTitle: "Busy loops per engine core", valAxisTitle: "Decode step time vs. alone (×)",
		valAxisMinVal: 0, valAxisMaxVal: 1.8, valAxisMajorUnit: 0.5, valAxisLabelFormatCode: "0.0",
		showLegend: true, legendPos: "t",
	}));
}
{
	const s = content("Off-sandbox work is small or fixable", null, "Public RL job records + microVM reruns | trace-character-20261109 §0, §2");
	const hdr = (t) => ({ text: t, options: { bold: true, fill: { color: "D9D9D9" } } });
	s.addTable([
		[hdr("Work"), hdr("Finding"), hdr("Remedy")],
		["Reward evaluation", "0.12× the agent's CPU; 2–3 run at once", "None needed"],
		["Env creation", "Rollouts read 2% of the image", "Lazy image loading"],
	], {
		x: X, y: 2.2, w: W, colW: [2.3, 3.9, 2.425], fontSize: 18, color: TEXT, valign: "middle",
		border: { type: "solid", pt: 1, color: "000000" }, margin: [6, 8, 6, 8], rowH: [0.55, 0.9, 0.9],
		objectName: "off-sandbox work",
	});
}

// ================================================================= 5. new case: image-grouped placement
divider(5, "What if memory sets density?", `Group by image; ${CNCS}es fix big groups`);
{
	const g = IP.density_gain.rows;
	const s = content("New case: memory limits density", [
		"CPU is overcommitted; each node caches its own copy of every image",
		`Grouping by image fits up to ${Math.max(...g.map((r) => r.G)).toFixed(2)}× more sandboxes, but unbalances CPU`,
	], "DSec (arXiv 2609.22978): EROFS on 3FS, per-node cache | image share of memory p50 0.21–0.27 (264 traces)");
	const IMG = { A: BLUE, B: ORANGE, C: GOLD, D: GREEN };
	const NODE_W = 1.95, NODE_H = 2.4, NODE_Y = 3.5;
	const SQ = 0.36, SQ_GAP = 0.08, DOT = 0.3, DOT_GAP = 0.12, ROW = 0.36;
	let n = 0;
	function node(x, label, images, sandboxes, cpu) {
		n += 1;
		s.addShape(pres.shapes.RECTANGLE, { x, y: NODE_Y, w: NODE_W, h: NODE_H, fill: { color: "FFFFFF" }, line: { color: "000000", width: 1.25 }, objectName: `node ${n}` });
		s.addText(label, { x, y: NODE_Y + 0.04, w: NODE_W, h: 0.3, fontSize: 13, bold: true, color: TEXT, align: "center", valign: "middle", margin: 0, isTextBox: true });
		s.addText("Image cache", { x: x + 0.12, y: NODE_Y + 0.34, w: NODE_W - 0.24, h: 0.24, fontSize: 10, color: MUTED, margin: 0, isTextBox: true });
		const x0 = x + (NODE_W - (4 * SQ + 3 * SQ_GAP)) / 2;
		images.forEach((k, i) => {
			s.addText(k, { shape: pres.shapes.RECTANGLE, x: x0 + i * (SQ + SQ_GAP), y: NODE_Y + 0.6, w: SQ, h: SQ, fill: { color: IMG[k] }, line: { color: "000000", width: 1 }, fontSize: 12, bold: true, color: TEXT, align: "center", valign: "middle", margin: 0, objectName: `image ${k}` });
		});
		s.addText("Sandboxes", { x: x + 0.12, y: NODE_Y + 1.04, w: NODE_W - 0.24, h: 0.24, fontSize: 10, color: MUTED, margin: 0, isTextBox: true });
		const d0 = x + (NODE_W - (4 * DOT + 3 * DOT_GAP)) / 2;
		sandboxes.split("").forEach((k, i) => {
			s.addShape(pres.shapes.OVAL, { x: d0 + (i % 4) * (DOT + DOT_GAP), y: NODE_Y + 1.3 + Math.floor(i / 4) * ROW, w: DOT, h: DOT, fill: { color: IMG[k] }, line: { color: "000000", width: 1 }, objectName: `sandbox ${k}` });
		});
		s.addText(cpu, { x: x - 0.2, y: NODE_Y + NODE_H + 0.06, w: NODE_W + 0.4, h: 0.32, fontSize: 15, bold: true, color: TEXT, align: "center", valign: "middle", margin: 0, isTextBox: true });
	}
	const head = (t, x) => s.addText(t, { x, y: 3.08, w: 4.3, h: 0.36, fontSize: 16, bold: true, color: TEXT, align: "center", valign: "middle", margin: 0, isTextBox: true });
	head("Spread placement (today)", 0.5);
	node(0.55, "Node 1", ["A", "B", "C", "D"], "ABCDBADC", "CPU 70%");
	node(2.85, "Node 2", ["A", "B", "C", "D"], "CDABDCBA", "CPU 70%");
	head("Grouped by image", 5.2);
	node(5.25, "Node 1", ["A", "B"], "AAABBBAAABBB", "CPU 60% → 70%");
	node(7.55, "Node 2", ["C", "D"], "CCCDDDCCCDDD", "CPU 80% → 70%");
	// Work moves from the busy node to the other one.
	s.addShape(pres.shapes.LINE, { x: 7.22, y: NODE_Y + NODE_H / 2, w: 0.31, h: 0, line: { color: "000000", width: 2.25, beginArrowType: "triangle" }, objectName: "move arrow" });
	s.addText(`with a ${CNCS}`, { x: 5.25, y: NODE_Y + NODE_H + 0.4, w: 4.25, h: 0.3, fontSize: 13, italic: true, color: MUTED, align: "center", valign: "middle", margin: 0, isTextBox: true });
	s.addShape(pres.shapes.LINE, { x: 5.0, y: 3.15, w: 0, h: 3.6, line: { color: "BFBFBF", width: 1, dashType: "dash" }, objectName: "panel divider" });
}
{
	const t = IP.throughput;
	const pick = (f) => t.b_labels.map((b, i) => (f(b, t.load_labels[i]) ? i : -1)).filter((i) => i >= 0);
	const b8 = pick((b) => b === "b 8").map((i) => t.grouped.throughput[i]);
	const full = pick((b, l) => b === "b 64" && l === "60% load").map((i) => t.grouped.util_max_pct[i]);
	const s = content("Grouping by image raises throughput", [
		`Under 80% load, extra sandboxes add throughput: ${Math.min(...b8).toFixed(2)}–${Math.max(...b8).toFixed(2)}× at b = 8`,
		`At b = 64 one node hits ${Math.min(...full)}–${Math.max(...full)}%; ${CNCS}es fix it`,
	], "Computed: 16 × 192 cores, 0.1 core per sandbox (assumed); fleet.py wait, bud05 clock; no LLM wait");
	// Multi-level categories, innermost level first.
	const labels = [t.b_labels, t.r_labels.map((r, i) => (i % 2 === 0 ? r : "")), t.load_labels.map((l, i) => (i % 4 === 0 ? l : ""))];
	s.addChart(pres.charts.BAR, [
		{ name: "Grouped by image", labels, values: t.grouped.throughput },
		{ name: `+ ${CNCS}`, labels, values: t.switch.throughput },
	], base({
		x: 0.5, y: 3.05, w: 9.0, h: 3.85, barGapWidthPct: 45, catAxisMultiLevelLabels: true,
		chartColors: [BLUE, GREEN], dataLabelFormatCode: "0.00", dataLabelFontSize: 10,
		catAxisLabelColor: TEXT, catAxisLabelFontSize: 12, valAxisLabelFormatCode: "0.0",
		valAxisMinVal: 0, valAxisMaxVal: 1.8, valAxisMajorUnit: 1,
		// The only gridline is at 1.0: spread placement.
		valGridLine: { color: "595959", size: 1.25, style: "dash" },
		catAxisTitle: "Load with spread placement, image share r, sandboxes per image b",
		valAxisTitle: "Throughput vs. spread placement (×)",
		showLegend: true, legendPos: "t",
	}));
}

// ================================================================= 6. sharing the page cache across nodes
// Diagram helpers: a labeled box with a black outline, and a straight arrow from (x1, y1) to (x2, y2).
function box(s, text, x, y, w, h, fill, opts = {}) {
	s.addText(text, Object.assign({ shape: pres.shapes.RECTANGLE, x, y, w, h, fill: { color: fill }, line: { color: "000000", width: 1.25 }, fontSize: 14, color: TEXT, align: "center", valign: "middle", margin: 4 }, opts));
}
function arrow(s, x1, y1, x2, y2, opts = {}) {
	s.addShape(pres.shapes.LINE, { x: Math.min(x1, x2), y: Math.min(y1, y2), w: Math.abs(x2 - x1), h: Math.abs(y2 - y1), flipH: x2 < x1, flipV: y2 < y1, line: Object.assign({ color: "000000", width: 1.75, endArrowType: opts.head === false ? undefined : "triangle" }, opts.line || {}) });
}
function note(s, text, x, y, w, opts = {}) {
	s.addText(text, Object.assign({ x, y, w, h: 0.3, fontSize: 13, color: MUTED, italic: true, align: "center", valign: "middle", margin: 0, isTextBox: true }, opts));
}
const PALE_GREEN = "E2F0D9", PALE_GOLD = "FFF2CC", PALE_GRAY = "EDEDED", PALE_ORANGE = "FBE5D6";

divider(6, "Can nodes share one page cache?", "Yes, if lookups tolerate stale data");
{
	const s = content("Goal: share the page cache across nodes", [
		"Today each node caches its own copy of the same image pages",
		"Goal: keep one copy in the CXL pool and let every node use it",
	], "Rollouts read 2% of the image; working set p50 0.13 GiB (264 traces) | trace-character-20261109 §3.4, §3.5");
	const head = (t, x) => s.addText(t, { x, y: 3.08, w: 4.3, h: 0.36, fontSize: 16, bold: true, color: TEXT, align: "center", valign: "middle", margin: 0, isTextBox: true });
	const SQ = 0.4;
	const squares = (x, y, keys) => keys.forEach((k, i) => box(s, k, x + i * (SQ + 0.1), y, SQ, SQ, { A: BLUE, B: ORANGE }[k], { fontSize: 13, bold: true, margin: 0 }));
	function nodeBox(x, label, copies) {
		box(s, "", x, 3.6, 1.8, 1.55, "FFFFFF");
		s.addText(label, { x, y: 3.65, w: 1.8, h: 0.3, fontSize: 13, bold: true, color: TEXT, align: "center", margin: 0, isTextBox: true });
		s.addText("Page cache", { x, y: 3.98, w: 1.8, h: 0.25, fontSize: 11, color: MUTED, align: "center", margin: 0, isTextBox: true });
		if (copies) squares(x + 0.45, 4.38, ["A", "B"]);
		else note(s, "no copy", x, 4.42, 1.8, { fontSize: 12 });
	}
	head("Today: a copy per node", 0.5);
	nodeBox(0.75, "Node 1", true);
	nodeBox(2.75, "Node 2", true);
	box(s, "Image storage", 0.75, 5.85, 3.8, 0.6, PALE_GRAY, { fontSize: 14 });
	arrow(s, 1.65, 5.85, 1.65, 5.17);
	arrow(s, 3.65, 5.85, 3.65, 5.17);
	head("Goal: one copy in CXL", 5.2);
	nodeBox(5.45, "Node 1", false);
	nodeBox(7.45, "Node 2", false);
	box(s, "", 5.45, 5.65, 3.8, 0.95, PALE_ORANGE);
	s.addText("CXL pool", { x: 5.55, y: 5.7, w: 1.4, h: 0.85, fontSize: 14, bold: true, color: TEXT, valign: "middle", margin: 0, isTextBox: true });
	squares(7.2, 5.92, ["A", "B"]);
	arrow(s, 6.35, 5.17, 7.3, 5.9);
	arrow(s, 8.35, 5.17, 7.8, 5.9);
	s.addShape(pres.shapes.LINE, { x: 5.0, y: 3.15, w: 0, h: 3.6, line: { color: "BFBFBF", width: 1, dashType: "dash" }, objectName: "panel divider" });
}
{
	const s = content("Non-coherent CXL hides the latest data", [
		"A node may not see another node's latest writes to the pool",
		"So exact metadata that many nodes update cannot live there",
	], "Multi-host CXL pool without hardware coherence across hosts (HANDOFF §2.3)");
	box(s, "", 0.7, 3.25, 3.0, 1.55, "FFFFFF");
	s.addText("Node A", { x: 0.7, y: 3.3, w: 3.0, h: 0.32, fontSize: 14, bold: true, color: TEXT, align: "center", margin: 0, isTextBox: true });
	box(s, "CPU cache:  X → frame 42", 0.95, 3.75, 2.5, 0.6, PALE_GREEN, { fontSize: 14 });
	note(s, "new, not written back", 0.7, 4.42, 3.0, { fontSize: 12 });
	box(s, "", 6.3, 3.25, 3.0, 1.55, "FFFFFF");
	s.addText("Node B", { x: 6.3, y: 3.3, w: 3.0, h: 0.32, fontSize: 14, bold: true, color: TEXT, align: "center", margin: 0, isTextBox: true });
	box(s, "reads:  X → none", 6.55, 3.75, 2.5, 0.6, "FFFFFF", { fontSize: 14 });
	s.addText("stale", { x: 6.3, y: 4.42, w: 3.0, h: 0.3, fontSize: 14, bold: true, color: "C00000", align: "center", margin: 0, isTextBox: true });
	box(s, "", 3.0, 5.6, 4.0, 1.05, PALE_ORANGE);
	s.addText("CXL pool: shared metadata", { x: 3.0, y: 5.63, w: 4.0, h: 0.32, fontSize: 14, bold: true, color: TEXT, align: "center", margin: 0, isTextBox: true });
	box(s, "X → none  (old)", 3.75, 5.98, 2.5, 0.5, "FFFFFF", { fontSize: 14 });
	arrow(s, 2.2, 4.8, 3.6, 5.6, { line: { dashType: "dash", color: "7F7F7F" } });
	note(s, "write stays in cache", 0.55, 5.3, 2.4, { fontSize: 12, align: "left" });
	arrow(s, 6.4, 5.6, 7.8, 4.8);
	note(s, "read gets the old value", 7.1, 5.3, 2.5, { fontSize: 12, align: "left" });
}
{
	const s = content("Use lookups that expect to be wrong", [
		"A Bloom filter already allows wrong answers; every hit is double-checked",
		"A stale filter costs a missed share or an extra check, never wrong data",
	], "One filter per VM in CXL, one writer each; tested on coherent QEMU only | cxl-data-pooling.md");
	const Y = 3.75, H = 0.95, MID = Y + H / 2;
	box(s, "Need page X", 0.5, Y, 1.5, H, "FFFFFF");
	box(s, "Bloom filters in CXL", 2.45, Y, 1.9, H, PALE_GOLD, { bold: true });
	box(s, "Double-check exact data", 4.85, Y, 2.0, H, LIGHT_BLUE);
	box(s, "Share the CXL copy", 7.35, Y, 2.0, H, PALE_GREEN, { bold: true });
	box(s, "Read from storage", 4.85, 5.75, 2.0, 0.8, PALE_GRAY);
	arrow(s, 2.0, MID, 2.45, MID);
	arrow(s, 4.35, MID, 4.85, MID);
	note(s, "maybe", 4.1, Y - 0.32, 1.0, { italic: false, bold: true, color: TEXT });
	arrow(s, 6.85, MID, 7.35, MID);
	note(s, "match", 6.6, Y - 0.32, 1.0, { italic: false, bold: true, color: TEXT });
	// "no": down from the filter, then right into "Read from storage".
	arrow(s, 3.4, Y + H, 3.4, 6.15, { head: false });
	arrow(s, 3.4, 6.15, 4.85, 6.15);
	note(s, "no", 3.45, 5.15, 0.6, { italic: false, bold: true, color: TEXT, align: "left" });
	arrow(s, 5.85, Y + H, 5.85, 5.75);
	note(s, "no match", 5.95, 5.05, 1.2, { italic: false, bold: true, color: TEXT, align: "left" });
	note(s, "stale bits: missed share", 0.3, 6.25, 3.0, { fontSize: 12, align: "right" });
	note(s, "wrong \"maybe\": one extra check", 7.0, 5.05, 2.6, { fontSize: 12, align: "left" });
}

// ================================================================= wrap-up
section("Summary");
{
	const s = content("Summary and open questions", null, "Two-node results: pool-mover-20261105");
	keyBox(s);
	s.addText("Open questions", { x: X, y: 3.25, w: W, h: 0.45, fontSize: 22, bold: true, color: TEXT, margin: 0, isTextBox: true });
	s.addText(paras([
		"Does a cross-server move also recover the clock?",
		"How large is the CXL tax at 4 GHz?",
		"Python RL needs only 0.04 cores per sandbox: is contention common?",
	].map((t) => ({ t, p: { bullet: { indent: 18 }, paraSpaceBefore: 10 } }))), { x: X, y: 3.8, w: W, h: 2.6, fontSize: 20, color: TEXT, valign: "top", margin: [0, 2, 0, 2], isTextBox: true, objectName: "open questions" });
}

// ---------------------------------------------------------------- write, fix paragraphs, theme
(async () => {
	await pres.writeFile({ fileName: OUT });
	const JSZip = require(require.resolve("jszip", { paths: [require.resolve("pptxgenjs")] }));
	const zip = await JSZip.loadAsync(fs.readFileSync(OUT));
	// pptxgenjs 3.12 writes an <a:pPr> before every run of a multi-run paragraph; only the one
	// before the first run is legal OOXML. Drop the rest.
	for (const name of Object.keys(zip.files).filter((n) => /^ppt\/slides\/slide\d+\.xml$/.test(n))) {
		let xml = await zip.file(name).async("string");
		xml = xml.replace(/<a:p>([\s\S]*?)<\/a:p>/g, (m, inner) => {
			const i = inner.indexOf("<a:r>");
			if (i < 0) return m;
			return `<a:p>${inner.slice(0, i)}${inner.slice(i).replace(/<a:pPr\b[^>]*\/>|<a:pPr\b[^>]*>[\s\S]*?<\/a:pPr>/g, "")}</a:p>`;
		});
		if (/<\/a:r>(?:(?!<\/a:p>)[\s\S])*?<a:pPr\b/.test(xml)) throw new Error(`${name}: <a:pPr> after a run remains`);
		zip.file(name, xml);
	}
	// Bars colored one by one (<c:dPt>) get no outline from pptxgenjs; give them the same black
	// outline as dataBorder gives whole series.
	for (const name of Object.keys(zip.files).filter((n) => /^ppt\/charts\/chart\d+\.xml$/.test(n))) {
		const xml = await zip.file(name).async("string");
		zip.file(name, xml.replace(/(<c:dPt>[\s\S]*?<c:spPr>\s*<a:solidFill>[\s\S]*?<\/a:solidFill>)(?!\s*<a:ln)/g,
			'$1<a:ln w="12700" cap="flat"><a:solidFill><a:srgbClr val="000000"/></a:solidFill><a:prstDash val="solid"/><a:round/></a:ln>'));
	}
	// The "Alone" base of the stacked breakdown is always 1.00; drop its labels.
	for (const name of Object.keys(zip.files).filter((n) => /^ppt\/charts\/chart\d+\.xml$/.test(n))) {
		const xml = await zip.file(name).async("string");
		let out = xml.replace(/<c:ser>(?:(?!<\/c:ser>)[\s\S])*?<c:v>Alone<\/c:v>[\s\S]*?<\/c:ser>/g, (ser) => ser.replace('<c:showVal val="1"/>', '<c:showVal val="0"/>'));
		// In the stacked chart, segments under 0.3 are too thin for a label; the axis shows them.
		if (out.includes('<c:grouping val="stacked"/>')) {
			out = out.replace(/<c:ser>[\s\S]*?<\/c:ser>/g, (ser) => {
				const val = (ser.match(/<c:val>[\s\S]*?<\/c:val>/) || [""])[0];
				const small = [...val.matchAll(/<c:pt idx="(\d+)">\s*<c:v>([^<]*)<\/c:v>/g)].filter((m) => +m[2] < 0.3).map((m) => m[1]);
				return small.length ? ser.replace("<c:dLbls>", "<c:dLbls>" + small.map((i) => `<c:dLbl><c:idx val="${i}"/><c:delete val="1"/></c:dLbl>`).join("")) : ser;
			});
		}
		zip.file(name, out);
	}
	for (const name of Object.keys(zip.files)) if (zip.files[name].dir) delete zip.files[name];
	fs.writeFileSync(OUT, await zip.generateAsync({ type: "nodebuffer", compression: "DEFLATE" }));
	const apply = process.env.APPLY_THEME;
	if (apply) {
		const { applyTheme } = require(apply);
		await applyTheme(OUT, THEME);
	} else {
		console.warn("APPLY_THEME not set: theme keeps pptxgenjs's Office palette (charts use hex colors and are unaffected).");
	}
	console.log(`wrote ${OUT}`);
})();
