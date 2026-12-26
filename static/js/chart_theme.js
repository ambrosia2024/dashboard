// Dark colours for every ECharts chart. Loaded right after echarts.min.js.
// The charts keep their light colours in their own code; in dark mode this file swaps the
// text, line and blue-scale colours on the way in. Risk colours (green, amber, red) are not
// in the list on purpose: they mean the same in both modes.
(function () {
  if (typeof echarts === "undefined" || document.documentElement.dataset.theme !== "dark") return;

  const INK = "#f0f3fa", TEXT = "#a9b5ca", LINE = "#2c3855", AXIS = "#46557a", SURFACE = "#16223d", RAISED = "#1c2a48";
  const SWAP = {
    // text
    "#112b39": INK, "#334155": "#cfd6e5", "#475467": "#cfd6e5", "#64748b": TEXT, "#8f97a6": TEXT, "#98a2b3": TEXT,
    // lines and backgrounds
    "#eef2f7": LINE, "#f2f4f7": LINE, "#dce3ed": AXIS, "#d0d5dd": AXIS, "#fff": SURFACE, "#ffffff": SURFACE,
    "rgba(255, 255, 255, 0.85)": "rgba(22, 34, 61, 0.85)",
    // blue scale: light = low and dark = high on white, the other way round on navy
    "#eaf3fd": "#1f3558", "#8fb3df": "#41679c", "#b8cce9": "#3b5f94", "#5b8ccb": "#4a80c8", "#376eb5": "#5b9bea", "#1b3f6e": "#b3d2fa",
    "rgba(55,110,181,.55)": "rgba(110,168,240,.75)",
  };

  function swap(value) {
    if (typeof value === "string") return SWAP[value.toLowerCase()] || value;
    if (Array.isArray(value)) return value.map(swap);
    if (value && Object.getPrototypeOf(value) === Object.prototype) {
      return Object.fromEntries(Object.entries(value).map(([key, v]) => [key, swap(v)]));
    }
    return value;  // numbers, functions, dates, gradients, DOM nodes
  }

  const axis = {
    axisLine: { lineStyle: { color: AXIS } }, axisTick: { lineStyle: { color: AXIS } },
    axisLabel: { color: TEXT }, nameTextStyle: { color: TEXT },
    splitLine: { lineStyle: { color: LINE } }, splitArea: { areaStyle: { color: [SURFACE, RAISED] } },
  };
  echarts.registerTheme("ws-dark", {
    darkMode: true,
    color: ["#5b9bea", "#91cc75", "#fac858", "#ee6666", "#73c0de", "#3ba272", "#fc8452", "#b07cc6", "#ea7ccc"],
    title: { textStyle: { color: INK }, subtextStyle: { color: TEXT } },
    legend: { textStyle: { color: TEXT }, pageTextStyle: { color: TEXT }, pageIconColor: TEXT, pageIconInactiveColor: AXIS },
    tooltip: {
      backgroundColor: RAISED, borderColor: AXIS, textStyle: { color: INK },
      axisPointer: { lineStyle: { color: AXIS }, crossStyle: { color: AXIS }, label: { backgroundColor: AXIS } },
    },
    dataZoom: { textStyle: { color: TEXT }, borderColor: AXIS },
    visualMap: { textStyle: { color: TEXT } },
    toolbox: { iconStyle: { borderColor: TEXT } },
    categoryAxis: axis, valueAxis: axis, timeAxis: axis, logAxis: axis,
  });

  const init = echarts.init;
  echarts.init = function (dom, theme, opts) {
    const chart = init(dom, theme || "ws-dark", opts);
    ["setOption", "showLoading", "getDataURL"].forEach((method) => {
      const original = chart[method];
      chart[method] = function (...args) { return original.apply(chart, args.map(swap)); };
    });
    return chart;
  };
})();
