// Builds BGE-M3_Topic_Classification_Metrics_Report.docx from metrics.json + charts/ (run compute_metrics.py and generate_charts.py first).
// node build_report.js   (needs the `docx` npm package: NODE_PATH=<dir with node_modules>)
const fs = require("fs");
const path = require("path");
const {
  Document, Packer, Paragraph, TextRun, Table, TableRow, TableCell, ImageRun, Header, Footer, AlignmentType, LevelFormat,
  HeadingLevel, BorderStyle, WidthType, ShadingType, PageNumber, PageBreak,
} = require("docx");

const H = __dirname;
const R = JSON.parse(fs.readFileSync(path.join(H, "metrics.json"), "utf8"));
const OUTFILE = path.join(H, "..", "BGE-M3_Topic_Classification_Metrics_Report.docx");
const E = R.ensemble, PS = R.per_seed_mean, SD = R.per_seed_std, PUB = R.published_A0_base, D = R.data, M = R.meta;

const f3 = (x) => x.toFixed(3);
const f4 = (x) => x.toFixed(4);
const pc = (x, d = 1) => (100 * x).toFixed(d) + "%";
const n0 = (x) => Number(x).toLocaleString("en-US");
const ci = (k) => `[${f3(PUB[k].lo)}, ${f3(PUB[k].hi)}]`;

const FONT = "Arial";
const INK = "1A1A1A", MUTE = "555555", HEAD = "1F3A5F", RULE = "C9D3E0", FILL = "E8EEF6", WARN = "FBE9D0";
const W = 9026; // A4 with 1-inch margins, in DXA

const run = (t, o = {}) => new TextRun({ text: t, font: FONT, size: o.size || 21, bold: o.bold, italics: o.italics, color: o.color || INK });
// rich text: segments split on ** for bold
const rich = (s, o = {}) => s.split("**").map((seg, i) => run(seg, { ...o, bold: i % 2 === 1 || o.bold }));
const para = (s, o = {}) => new Paragraph({ children: rich(s, o), spacing: { after: o.after ?? 120, line: 288 }, alignment: o.align, keepNext: o.keepNext });
const bullet = (s, lvl = 0) => new Paragraph({ children: rich(s), numbering: { reference: "bul", level: lvl }, spacing: { after: 70, line: 280 } });
const h1 = (t) => new Paragraph({ heading: HeadingLevel.HEADING_1, children: [new TextRun({ text: t, font: FONT })], pageBreakBefore: false });
const h2 = (t) => new Paragraph({ heading: HeadingLevel.HEADING_2, children: [new TextRun({ text: t, font: FONT })] });
const note = (s) => new Paragraph({ children: rich(s, { size: 18, color: MUTE, italics: true }), spacing: { after: 160, line: 260 } });
const caption = (s) => new Paragraph({ children: rich(s, { size: 18, color: MUTE, bold: false }), spacing: { before: 60, after: 160 }, keepNext: false });

const border = { style: BorderStyle.SINGLE, size: 4, color: RULE };
const borders = { top: border, bottom: border, left: border, right: border };
function cell(text, w, o = {}) {
  return new TableCell({
    width: { size: w, type: WidthType.DXA }, borders,
    shading: o.fill ? { fill: o.fill, type: ShadingType.CLEAR, color: "auto" } : undefined,
    margins: { top: 50, bottom: 50, left: 90, right: 90 },
    children: [new Paragraph({ alignment: o.align || AlignmentType.LEFT, spacing: { after: 0 }, children: rich(String(text), { size: o.size || 18, bold: o.bold }) })],
  });
}
// cols: [{h, w, align}] ; rows: array of arrays (strings) ; opts.fills: fn(rowIdx, colIdx, row) -> fill | undefined
function table(cols, rows, opts = {}) {
  const size = opts.size || 18;
  const head = new TableRow({ tableHeader: true, cantSplit: true, children: cols.map((c) => cell(c.h, c.w, { fill: FILL, bold: true, align: c.align === "r" ? AlignmentType.RIGHT : AlignmentType.LEFT, size })) });
  const body = rows.map((r, i) => new TableRow({ cantSplit: true, children: r.map((v, j) => cell(v, cols[j].w, { size, align: cols[j].align === "r" ? AlignmentType.RIGHT : AlignmentType.LEFT, fill: opts.fills ? opts.fills(i, j, r) : undefined, bold: opts.boldRows && opts.boldRows.includes(i) })) }));
  return new Table({ width: { size: cols.reduce((a, c) => a + c.w, 0), type: WidthType.DXA }, columnWidths: cols.map((c) => c.w), rows: [head, ...body] });
}
const img = (file, wpx, hpx) => new Paragraph({ alignment: AlignmentType.CENTER, spacing: { before: 120, after: 40 }, keepNext: true,
  children: [new ImageRun({ type: "png", data: fs.readFileSync(path.join(H, "charts", file)), transformation: { width: wpx, height: hpx }, altText: { title: file, description: file, name: file } })] });
const gap = () => new Paragraph({ spacing: { after: 120 }, children: [] });

// ------------------------------------------------------------------ content
const C = [];

// Title block
C.push(new Paragraph({ spacing: { before: 0, after: 80 }, children: [new TextRun({ text: "BGE-M3 Topic Classification", font: FONT, size: 44, bold: true, color: HEAD })] }));
C.push(new Paragraph({ spacing: { after: 80 }, children: [new TextRun({ text: "Performance and training-data report", font: FONT, size: 32, color: HEAD })] }));
C.push(new Paragraph({ spacing: { after: 200 }, border: { bottom: { style: BorderStyle.SINGLE, size: 8, color: HEAD, space: 6 } },
  children: [run("A0 model (frozen BGE-M3 encoder + five linear heads), taxonomy v4.1, as used in GDELT_Topic_Metrics_Pipeline.  17 November 2026.", { size: 20, color: MUTE })] }));

// 1 Summary
C.push(h1("1. Summary"));
C.push(para(`The topic classifier in the GDELT pipeline is the **A0 model**: the BAAI/bge-m3 encoder (frozen, not fine-tuned) with one linear head per level of the taxonomy, averaged over five seeds. Each article gets one of ${M.categories} categories; its topic (${M.topics} classes) and domain (${M.domains} classes) are the parents of that category. The table gives the results of that exact decode on the held-out TEST set of ${n0(M.test)} articles.`));
const T1 = [
  ["Domain (10 classes)", f3(E.domain.micro_f1), f3(E.domain.macro_f1), f3(E.domain.macro_precision), f3(E.domain.macro_recall)],
  ["Topic (38 classes)", f3(E.topic.micro_f1), f3(E.topic.macro_f1), f3(E.topic.macro_precision), f3(E.topic.macro_recall)],
  ["Category (105 classes)", f3(E.category.micro_f1), f3(E.category.macro_f1), f3(E.category.macro_precision), f3(E.category.macro_recall)],
];
C.push(table([{ h: "Level", w: 2826 }, { h: "Micro-F1", w: 1550, align: "r" }, { h: "Macro-F1", w: 1550, align: "r" }, { h: "Macro-precision", w: 1550, align: "r" }, { h: "Macro-recall", w: 1550, align: "r" }], T1));
C.push(caption("Table 1. Production decode (mean of the five seed softmaxes; topic and domain = parents of the predicted category), TEST set, 13,189 articles. Micro-F1 equals accuracy for single-label classification."));
C.push(bullet(`**Training data:** ${n0(M.train)} articles to train, ${n0(M.validation)} for validation and early stopping, ${n0(M.test)} held out for the test (${n0(M.total)} in total), split by near-duplicate cluster so no story crosses splits. Training articles per category range from ${D.train_category_min} to ${n0(D.train_category_max)} (median ${n0(D.train_category_median)}).`));
C.push(bullet(`**Best and weakest areas:** domain-level F1 is 0.86 to 0.96 for every domain. The weakest topics are D01.T04 Diplomatic & Economic Coercion (F1 ${f3(R.per_topic.find((t) => t.id === "D01.T04").f1)}), D01.T01 Threats & Coercive Signalling (${f3(R.per_topic.find((t) => t.id === "D01.T01").f1)}) and D04.T03 Maritime Domain Awareness (${f3(R.per_topic.find((t) => t.id === "D04.T03").f1)}).`));
C.push(bullet(`**Precision against recall:** they are close at every level (topic macro-precision ${f3(E.topic.macro_precision)}, macro-recall ${f3(E.topic.macro_recall)}); recall is lower than precision at category level (${f3(E.category.macro_recall)} against ${f3(E.category.macro_precision)}), consistent with the published finding that rare categories are under-predicted (predicted / actual 0.83).`));
C.push(bullet(`**Confidence floor:** keeping only articles whose topic mass is at least 0.65 gives topic micro-F1 ${pc(R.topic_mass_floor_test.find((c) => c.tau === 0.65).accuracy)} on ${pc(R.topic_mass_floor_test.find((c) => c.tau === 0.65).coverage)} of articles.`));
C.push(new Paragraph({ spacing: { before: 120, after: 160 }, shading: { fill: WARN, type: ShadingType.CLEAR, color: "auto" }, border: { left: { style: BorderStyle.SINGLE, size: 18, color: "D98B2B", space: 8 } },
  children: rich(`**Read these scores as agreement with the training labels, not as accuracy.** The labels are legacy labels (embedding retrieval followed by Gemma validation); they were not checked by people. Against an independent set of ChatGPT labels the same model agrees at topic level on only about 50% of articles, and the legacy labels themselves agree with ChatGPT on about 51% (section 7).`, { size: 20 }) }));

// 2 Model
C.push(h1("2. The model and how the pipeline uses it"));
C.push(table([{ h: "Part", w: 2000 }, { h: "Description", w: 7026 }], [
  ["Encoder", "BAAI/bge-m3, 567.8 million parameters, dense CLS vector, L2-normalised, 1,024 dimensions. Frozen: no encoder weight is trained."],
  ["Heads", "One linear layer per level (domain 10, topic 38, category 105, sub-topic 297), each with a per-level standardisation (mean and standard deviation from the training split only). These heads are the only trained part."],
  ["Ensemble", "Five seeds (42 to 46); the five softmax outputs are averaged."],
  ["Decode used in production", "Category = argmax of the category head. Topic and domain are the parents of that category. No logit adjustment is applied. The out-of-scope gate for D00 is a separate step, not part of this classifier."],
  ["Taxonomy", `Version 4.1: ${M.domains} domains, ${M.topics} topics, ${M.categories} categories, 297 sub-topics. D00 (Non-relevant / Other) is one of the ${M.domains} domains and has its own topic and categories.`],
  ["Deployed weights", "The five head files in GDELT_Topic_Metrics_Pipeline/assets/heads are byte-identical (same SHA-256) to the A0 heads that were evaluated, so the numbers in this report apply to the deployed model."],
]));
C.push(gap());

// 3 Training data
C.push(h1("3. Training data quantity"));
C.push(h2("3.1 Where the articles come from"));
C.push(para("The labelled articles come from the topic dataset table (rows with validation status \"valid\"). They were filtered and de-duplicated before the split:"));
C.push(table([{ h: "Step", w: 6000 }, { h: "Articles", w: 3026, align: "r" }], [
  ["Valid rows in the topic dataset", "126,165"],
  ["Eligible after quality filtering", "117,536"],
  ["Exported with a category label (105 categories) after merging near-duplicates (one canonical article per cluster; Wikipedia and cross-category conflict clusters excluded)", "87,984"],
  ["With a stored BGE-M3 vector, used for training and evaluation", n0(M.total)],
]));
C.push(caption("Table 2. Data funnel (from the A0 pipeline map written 2026-10-22; the final count is the size of the cached training file)."));
C.push(h2("3.2 Split sizes"));
C.push(table([{ h: "Split", w: 1700 }, { h: "Articles", w: 1500, align: "r" }, { h: "Share", w: 1100, align: "r" }, { h: "Used for", w: 4726 }], [
  ["Train", n0(M.train), pc(M.train / M.total), "Fitting the linear heads (and the standardisation statistics)"],
  ["Validation", n0(M.validation), pc(M.validation / M.total), "Early stopping on macro-F1, and choosing the optional logit-adjustment strength"],
  ["Test", n0(M.test), pc(M.test / M.total), "One final evaluation; not used for any choice"],
  ["Total", n0(M.total), "100.0%", "70 / 15 / 15 split at cluster level (near-duplicates stay in one split)"],
], { boldRows: [3] }));
C.push(caption("Table 3. The three splits."));
C.push(h2("3.3 Articles per domain"));
const dom = D.domains.map((d, i) => [d, D.domain_names[i], n0(D.by_split.train.domain[i]), n0(D.by_split.validation.domain[i]), n0(D.by_split.test.domain[i]), pc(D.by_split.train.domain[i] / M.train)]);
C.push(table([{ h: "ID", w: 700 }, { h: "Domain", w: 3826 }, { h: "Train", w: 1000, align: "r" }, { h: "Validation", w: 1200, align: "r" }, { h: "Test", w: 1100, align: "r" }, { h: "Train share", w: 1200, align: "r" }], dom));
C.push(caption("Table 4. Articles per domain and split. The splits keep the same domain proportions."));
C.push(img("train_by_domain.png", 600, 327));
C.push(caption("Figure 1. Training articles per domain."));
C.push(h2("3.4 Class imbalance"));
C.push(bullet(`Training articles per **category** range from ${D.train_category_min} (${D.train_category_min_id}) to ${n0(D.train_category_max)} (${D.train_category_max_id}); the median is ${n0(D.train_category_median)}. ${D.categories_under_100_train} categories have fewer than 100 training articles and ${D.categories_under_200_train} have fewer than 200.`));
C.push(bullet(`Per **domain**, D09, D05 and D01 hold about 15% to 17% each; D06 holds ${pc(D.by_split.train.domain[6] / M.train)} and D00 ${pc(D.by_split.train.domain[0] / M.train)}. Topic counts are in Table 8 and category counts in Appendix A.`));
C.push(bullet("The heads were trained on the natural class mix with plain cross-entropy. The optional logit adjustment (strength 0.25) raises recall of rare categories by 2.6 points at a cost of 3.9 points of rare-class precision and leaves macro-F1 unchanged, so the pipeline does not apply it."));
C.push(h2("3.5 How the heads were trained"));
C.push(para("AdamW, learning rate 0.002, weight decay 0.01, batch size 512, at most 8,000 steps with an evaluation every 250 steps and patience 8. Early stopping used validation macro-F1. Training works on cached BGE-M3 vectors and takes about 5.5 seconds per head per seed on a GPU. Five seeds (42 to 46) were trained for every level."));

// 4 Protocol
C.push(h1("4. How the scores are defined"));
C.push(table([{ h: "Score", w: 2200 }, { h: "Definition", w: 6826 }], [
  ["Precision (per class)", "Of the articles the model put in the class, the share that really belong there (true positives / predicted)."],
  ["Recall (per class)", "Of the articles that belong to the class, the share the model found (true positives / actual)."],
  ["F1 (per class)", "Harmonic mean of that class's precision and recall."],
  ["Micro-F1", "Pool every decision, then compute F1. With one label per article, micro-precision, micro-recall and micro-F1 are all equal to accuracy."],
  ["Macro-F1 / macro-precision / macro-recall", "The plain average over classes, so a class of 17 test articles counts as much as one of 2,000. This is the stricter score for imbalanced data."],
  ["Weighted-F1", "Average over classes weighted by the number of test articles in each class."],
]));
C.push(gap());
C.push(para(`The TEST set is ${n0(M.test)} articles. Published 95% intervals come from a paired bootstrap over test clusters (1,000 resamples). Every value in this report was recomputed from the stored predictions and agrees with the published benchmark to four decimals (Appendix B).`));

// 5 Results
C.push(h1("5. Results"));
C.push(h2("5.1 Headline scores at every level"));
C.push(para(`Two views of the same model are given. The **published benchmark** is the mean of the five single-seed models with a bootstrap interval. The **production ensemble** averages the five seeds' probabilities, as the pipeline does, and is 0.5 to 1.2 points better because averaging smooths the seeds' errors.`));
const mk = (src) => (lvl, key) => [lvl, f3(src[key].micro_f1), f3(src[key].macro_f1), f3(src[key].macro_precision), f3(src[key].macro_recall), f3(src[key].weighted_f1)];
const colsH = [{ h: "Level", w: 2226 }].concat(["Micro-F1", "Macro-F1", "Macro-precision", "Macro-recall", "Weighted-F1"].map((h) => ({ h, w: 1360, align: "r" })));
const pubRow = mk(PS), ensRow = mk({ domain_derived: E.domain, topic_derived: E.topic, category: E.category });
C.push(table(colsH, [pubRow("Domain (10 classes)", "domain_derived"), pubRow("Topic (38 classes)", "topic_derived"), pubRow("Category (105 classes)", "category")]));
C.push(caption(`Table 5. Published benchmark: mean of the five single-seed models, TEST. Topic and domain are derived from the predicted category. Published 95% intervals: category micro-F1 ${f3(PUB.accuracy.value)} ${ci("accuracy")}, category macro-F1 ${f3(PUB.macro_f1.value)} ${ci("macro_f1")}, topic micro-F1 ${f3(PUB.topic_accuracy_derived_from_category.value)} ${ci("topic_accuracy_derived_from_category")}, domain micro-F1 ${f3(PUB.domain_accuracy_derived_from_category.value)} ${ci("domain_accuracy_derived_from_category")}. The spread across the five seeds is small (category macro-F1 standard deviation ${f4(SD.category.macro_f1)}).`));
C.push(table(colsH, [ensRow("Domain (10 classes)", "domain_derived"), ensRow("Topic (38 classes)", "topic_derived"), ensRow("Category (105 classes)", "category")]));
C.push(caption("Table 6. Production ensemble (mean of the five seeds' probabilities), TEST. These are the figures in Table 1, with weighted-F1 added."));
C.push(para(`The separate topic and domain heads, which the pipeline keeps only for audit, score lower: topic head micro-F1 ${f3(PS.topic_direct.micro_f1)} (macro-F1 ${f3(PS.topic_direct.macro_f1)}), domain head ${f3(PS.domain_direct.micro_f1)} (macro-F1 ${f3(PS.domain_direct.macro_f1)}). Using the category head's parent chain is better at both levels. The sub-topic level is not recommended for use: sub-topic accuracy is ${f3(PUB.subtopic_accuracy.value)} and macro-F1 ${f3(PUB.subtopic_macro_f1.value)}.`));

C.push(h2("5.2 Domains"));
C.push(table([{ h: "ID", w: 650 }, { h: "Domain", w: 3376 }, { h: "Precision", w: 1000, align: "r" }, { h: "Recall", w: 900, align: "r" }, { h: "F1", w: 800, align: "r" }, { h: "Test n", w: 1000, align: "r" }, { h: "Train n", w: 1300, align: "r" }],
  R.per_domain.map((x) => [x.id, x.name, f3(x.precision), f3(x.recall), f3(x.f1), n0(x.support), n0(x.train)])));
C.push(caption("Table 7. Precision, recall and F1 per domain (production ensemble, TEST)."));
C.push(para("D06 (Borders, Territory & Transboundary Resources) is the weakest domain: it is the smallest in-scope domain and its recall is 0.849. D00 scores well here (precision 0.964, recall 0.954), but D00 is only 1.5% of this data set; that does not carry over to a live feed where most articles are out of scope (section 7)."));

C.push(h2("5.3 Topics"));
C.push(img("f1_by_topic.png", 600, 663));
C.push(caption("Figure 2. F1 per topic (production ensemble, TEST). The orange line is the macro-F1 over the 38 topics."));
const lowTopic = (i, j, r) => (j === 4 && Number(r[4]) < 0.8 ? WARN : undefined);
C.push(table([{ h: "ID", w: 800 }, { h: "Topic", w: 3326 }, { h: "Prec.", w: 800, align: "r" }, { h: "Recall", w: 800, align: "r" }, { h: "F1", w: 800, align: "r" }, { h: "Test n", w: 1000, align: "r" }, { h: "Train n", w: 1500, align: "r" }],
  R.per_topic.map((x) => [x.id, x.name, f3(x.precision), f3(x.recall), f3(x.f1), n0(x.support), n0(x.train)]), { size: 16, fills: lowTopic }));
C.push(caption("Table 8. Precision, recall and F1 per topic with test and training counts. Shaded cells: F1 below 0.80."));
C.push(h2("5.4 Where the errors are"));
const conf = R.top_topic_confusions.slice(0, 8).map((x) => [`${x.true} ${x.true_name}`, `${x.pred} ${x.pred_name}`, String(x.count), pc(x.share_of_true)]);
C.push(table([{ h: "True topic", w: 3300 }, { h: "Predicted as", w: 3300 }, { h: "Articles", w: 1000, align: "r" }, { h: "Share of true", w: 1426, align: "r" }], conf, { size: 17 }));
C.push(caption("Table 9. The eight most frequent topic confusions (production ensemble, TEST)."));
C.push(bullet("**Coercion topics overlap with economic and diplomatic ones.** Threats & Coercive Signalling (D01.T01) and Diplomatic & Economic Coercion (D01.T04) are the two weakest topics; about 12% of D01.T04 articles are placed in D03.T01 Economic, Trade & Sanctions Relations."));
C.push(bullet("**The terrorism topics are close to each other.** Terrorism & Militant Attacks (D09.T01), Radicalisation, Financing & Trafficking (D09.T02), Narcotics (D09.T05) and Counter-Terrorism (D09.T04) are confused with one another."));
C.push(bullet("**The weakest categories are small and similar to a sibling.** The five lowest category F1 values are D07.T03.C03 (0.500), D01.T01.C01 (0.558), D03.T01.C02 (0.563), D01.T01.C02 (0.589) and D07.T02.C04 (0.609); see Appendix A."));

C.push(h2("5.5 Keeping only confident articles"));
const flr = R.topic_mass_floor_test.map((c) => [c.tau.toFixed(2), pc(c.coverage), f3(c.accuracy), f3(c.macro_f1), f3(c.macro_precision), f3(c.macro_recall)]);
C.push(table([{ h: "Minimum topic mass", w: 2200 }, { h: "Coverage", w: 1300, align: "r" }, { h: "Micro-F1", w: 1300, align: "r" }, { h: "Macro-F1", w: 1400, align: "r" }, { h: "Macro-prec.", w: 1400, align: "r" }, { h: "Macro-recall", w: 1426, align: "r" }], flr));
C.push(caption("Table 10. Topic scores on the articles whose topic mass (the summed probability of the topic's categories) reaches the floor; the rest are left unassigned. TEST set; topic taken as the topic with the highest mass."));
C.push(img("confidence_floor.png", 600, 318));
C.push(caption("Figure 3. Coverage against quality as the floor rises."));
C.push(para("A floor of 0.65, the value in the pipeline guide, keeps 86.0% of articles and lifts topic micro-F1 from 0.877 to 0.929 and macro-F1 from 0.873 to 0.922. This trades coverage for precision; it does not make the labels better than they are."));

C.push(h2("5.6 Why this architecture"));
C.push(img("architectures.png", 600, 318));
C.push(caption("Figure 4. Category-level macro-F1, macro-precision and macro-recall of the six systems in the same benchmark (TEST, 105 categories, five-seed means; the y-axis starts at zero)."));
C.push(para(`A0 (frozen encoder with linear heads) was best on every score. Replacing the linear heads with a small network (A1) lost 0.6 points of macro-F1; fine-tuning the encoder with LoRA (A2) lost 1.6 points; the hierarchical variants (A3, A3C) lost 6.9 and 7.2 points; and a different encoder (A4, Laya) lost 11.8 points. The confidence intervals of each difference exclude zero. The LoRA runs were still improving at their last checkpoint, so this measures that training budget, not the limit of fine-tuning.`));

// 6 follow-up experiment
C.push(h1("6. A later improvement experiment (not deployed)"));
C.push(para("A separate training study on the 38 topics (folder TM_Training) tested ways to improve the frozen heads on the validation split, with the test split untouched. The adopted combination (label smoothing 0.1, down-weighting of suspected label noise, and blending the category head into the topic score with weight 0.5) raised validation topic macro-F1 to **0.887** (95% interval 0.881 to 0.893) against 0.852 for a reproduction of the A1 head, and passed its gate. A LoRA fine-tune of BGE-M3 reached 0.848 on the same validation split and failed its gate."));
C.push(note("These validation numbers are not comparable with the TEST numbers above (different split, different label mix, and a different baseline), and the improved heads are not deployed: the heads in the pipeline are the original A0 heads. Treat 0.887 as a pointer to possible gains, to be confirmed on the test split."));

// 7 limits
C.push(h1("7. How far to trust these numbers"));
C.push(bullet("**The labels are not ground truth.** Training, validation and test labels all come from the same legacy process. The scores measure how well the model reproduces it. On an independent ChatGPT-labelled set (5,910 in-scope articles, out-of-fold predictions) topic accuracy was 49.6%; the legacy label itself agrees with ChatGPT at topic level on 50.8%, and the model agrees with the legacy label on 88.1%. The gap is label disagreement and cannot be closed by thresholds."));
C.push(bullet(`**Small classes have wide uncertainty.** The rare categories have between 10 and 37 test articles, so their F1 values carry wide intervals (the published rare-class F1 is 0.705, interval 0.636 to 0.752).`));
C.push(bullet("**No out-of-scope answer.** The classifier always returns a real category. In a live check (earlier project note), 23 of 41 non-relevant articles still received a real category. The D00 gate is a separate component, and the D00 scores in this report come from a data set where D00 is only 1.5% of articles."));
C.push(bullet("**Confidence is over-confident on live data.** Test calibration is good (expected calibration error 0.033), but earlier notes record about 0.49 on a live feed. Do not read the probability as the chance of being right."));
C.push(bullet("**Vector mismatch for fresh text.** The heads were trained on the BGE-M3 vectors stored in the search index. The pipeline uses those stored vectors; a fresh encode (up to 8,192 tokens) is only a fallback. A separate check found that re-encoding at 1,024 tokens agrees with the stored vectors on category for 95% of articles, so fresh encodes can differ from the evaluated setting."));
C.push(bullet("**Short and non-news text.** Content under 300 characters, non-news pages and non-English text are less reliable; the training data is English-centric."));

// 8 recommendations
C.push(h1("8. Recommended use"));
C.push(bullet("Use **domain and topic**; do not rely on category or sub-topic."));
C.push(bullet("Treat articles with topic mass below about 0.65 as unassigned if precision matters more than coverage (Table 10)."));
C.push(bullet("Report these results as agreement with legacy labels. A person-checked sample, or the independent labels, should be used before quoting accuracy."));
C.push(bullet("To improve the weakest topics (D01.T01, D01.T04, D04.T03, D06.T01), the most direct options are more or cleaner training labels for the overlapping coercion and terrorism topics, and the validated improvements from section 6, confirmed on the test split."));

// Appendix A
C.push(new Paragraph({ children: [new PageBreak()] }));
C.push(h1("Appendix A. All 105 categories"));
C.push(note("Production ensemble, TEST. Shaded F1 below 0.70. Train n and Test n are article counts in each split."));
const lowCat = (i, j, r) => (j === 4 && Number(r[4]) < 0.7 ? WARN : undefined);
C.push(table([{ h: "ID", w: 1150 }, { h: "Category", w: 3376 }, { h: "Prec.", w: 750, align: "r" }, { h: "Recall", w: 750, align: "r" }, { h: "F1", w: 750, align: "r" }, { h: "Test n", w: 1000, align: "r" }, { h: "Train n", w: 1250, align: "r" }],
  R.per_category.map((x) => [x.id, x.name, f3(x.precision), f3(x.recall), f3(x.f1), n0(x.support), n0(x.train)]), { size: 15, fills: lowCat }));

// Appendix B
C.push(h1("Appendix B. Sources and reproducibility"));
const xc = R.crosscheck_vs_published;
const xrows = Object.keys(xc).map((k) => [k.replace(/_/g, " "), f4(xc[k].recomputed), f4(xc[k].published), xc[k].abs_diff < 5e-5 ? "match" : f4(xc[k].abs_diff)]);
C.push(table([{ h: "Metric (single-seed mean, TEST)", w: 4426 }, { h: "Recomputed", w: 1500, align: "r" }, { h: "Published", w: 1500, align: "r" }, { h: "Difference", w: 1600, align: "r" }], xrows, { size: 17 }));
C.push(caption("Table B1. Recomputation from the stored predictions against the published benchmark file. Differences are below 0.00005."));
C.push(bullet("Predictions and metrics: TM_Data/imbalance/artifacts/benchmark/final_v7 (FINAL_BENCHMARK_REPORT.md, FINAL_TEST_METRICS.csv, FINAL_PER_CATEGORY.csv, PREDICTIONS_TEST/A0_base.npz)."));
C.push(bullet("Training vectors, labels and splits: TM_Data/imbalance/cache/phase_b/data.npz (87,935 articles). Model description and data funnel: TM_Data/A0_BGEM3_MODEL_PIPELINE_MAP.md."));
C.push(bullet("Deployed heads and decode: GDELT_Topic_Metrics_Pipeline/assets/heads and tmc/classify/a0_model.py. Independent-label comparison and confidence-floor study: TM_V2_Approach/reports/scope_eval_v1/BASELINE_REPORT.md. Improvement experiment: TM_Training/runs/stage1."));
C.push(bullet("Recomputation: GDELT_Topic_Metrics_Pipeline/metrics_report/compute_metrics.py (read-only; writes metrics.json), generate_charts.py and build_report.js. The production-ensemble scores were computed here from the cached test vectors and the five head files."));

// ------------------------------------------------------------------ document
const doc = new Document({
  creator: "Analysis", title: "BGE-M3 Topic Classification: Performance and Training-Data Report",
  styles: {
    default: { document: { run: { font: FONT, size: 21, color: INK } } },
    paragraphStyles: [
      { id: "Heading1", name: "Heading 1", basedOn: "Normal", next: "Normal", quickFormat: true, run: { font: FONT, size: 30, bold: true, color: HEAD }, paragraph: { spacing: { before: 360, after: 140 }, keepNext: true, outlineLevel: 0 } },
      { id: "Heading2", name: "Heading 2", basedOn: "Normal", next: "Normal", quickFormat: true, run: { font: FONT, size: 24, bold: true, color: HEAD }, paragraph: { spacing: { before: 240, after: 100 }, keepNext: true, outlineLevel: 1 } },
    ],
  },
  numbering: { config: [{ reference: "bul", levels: [{ level: 0, format: LevelFormat.BULLET, text: "•", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 540, hanging: 270 } } } }] }] },
  sections: [{
    properties: { page: { size: { width: 11906, height: 16838 }, margin: { top: 1300, right: 1440, bottom: 1200, left: 1440 } } },
    headers: { default: new Header({ children: [new Paragraph({ alignment: AlignmentType.RIGHT, children: [run("BGE-M3 topic classification: performance and training data", { size: 16, color: MUTE })] })] }) },
    footers: { default: new Footer({ children: [new Paragraph({ alignment: AlignmentType.CENTER, children: [new TextRun({ text: "Page ", font: FONT, size: 16, color: MUTE }), new TextRun({ children: [PageNumber.CURRENT], font: FONT, size: 16, color: MUTE })] })] }) },
    children: C,
  }],
});
Packer.toBuffer(doc).then((b) => { fs.writeFileSync(OUTFILE, b); console.log("wrote", OUTFILE, b.length); });
