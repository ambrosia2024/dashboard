// static/js/pages/dashboard/risk/config.js
// Central config so thresholds/legends are in one place.

window.RISK_CONFIG = {
    relativeBands: [
        { maxPct: 10,  label: "Small (<10%)",        color: "#6cc070" },
        { maxPct: 25,  label: "Moderate (10–25%)",   color: "#ffbf00" },
        { maxPct: 50,  label: "Large (25–50%)",      color: "#ff7f0e" },
        { maxPct: 1e9, label: "Significant (>50%)",  color: "#d62728" }
    ],

    // Default toxin action limit (μg/kg) for prototype; override per-toxin later
    defaultToxinLimit: 12,
    // Rolling window for cases smoothing
    rollingWindow: 3
};

// ---- rolling demo window and the "today" marker ------------------------------
// The demo charts show 12 months back and 24 months ahead of the current month,
// so they never look stale and the months ahead stay in view. The series behind
// them is one climate projection, not a forecast: every time axis marks today
// and labels the right-hand side as projected.
window.RISK_DEMO_MONTHS_BACK = 12;
window.RISK_DEMO_MONTHS_AHEAD = 24;

window.riskDemoWindow = function () {
    const now = new Date();
    const first = new Date(Date.UTC(now.getFullYear(), now.getMonth() - window.RISK_DEMO_MONTHS_BACK, 1));
    const last = new Date(Date.UTC(now.getFullYear(), now.getMonth() + window.RISK_DEMO_MONTHS_AHEAD + 1, 0));
    const years = [];
    for (let y = first.getUTCFullYear(); y <= last.getUTCFullYear(); y++) years.push(y);
    return { start: first.toISOString().slice(0, 10), end: last.toISOString().slice(0, 10), years };
};

// First day of the current month, as the ISO date the demo rows are stamped with.
window.riskTodayISO = function () {
    const now = new Date();
    return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-01`;
};

// A dashed vertical line at the first point of the current month, for a category
// axis whose labels are `x` and whose rows carry ISO dates. null when today is
// outside the plotted rows.
window.riskTodayMarker = function (rows, x) {
    const today = window.riskTodayISO();
    const idx = (rows || []).findIndex(r => ((r && r.date) || "") >= today);
    if (idx < 1 || idx >= (x || []).length) return null;
    return {
        name: "today",
        xAxis: x[idx],
        lineStyle: { type: "dashed", color: "#D97706", width: 1.2 },
        label: { formatter: "today · projected →", position: "insideEndTop", color: "#D97706", fontSize: 10 }
    };
};

// Small helper: map a risk multiplier (e.g. 3.1) to a colour
window.classifyRelativeIncrease = function (current, baseline) {
    if (baseline <= 0 || baseline == null) return window.RISK_CONFIG.relativeBands[3];
    const pct = ((current - baseline) / baseline) * 100;
    return window.RISK_CONFIG.relativeBands.find(b => pct < b.maxPct) || window.RISK_CONFIG.relativeBands.at(-1);
};
