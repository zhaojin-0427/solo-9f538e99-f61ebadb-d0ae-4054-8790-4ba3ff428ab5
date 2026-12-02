/* 新开领用单页：板号失焦 / 选择时拉取当前合格区间，服务端仍是开单唯一依据。 */
(function () {
  "use strict";
  var input = document.getElementById("board-no-input");
  var card = document.getElementById("current-card");
  var missing = document.getElementById("current-missing");
  if (!input || !card) return;

  function mm(v) {
    if (v === null || v === undefined) return "∞";
    return Number(v).toFixed(3);
  }

  function showMissing(msg) {
    card.classList.add("hidden");
    missing.classList.remove("hidden");
    if (msg) missing.textContent = msg;
  }

  function renderBoard(b) {
    missing.classList.add("hidden");
    card.classList.remove("hidden");
    card.innerHTML =
      '<div class="current-card-label">该板号当前合格区间（开单将以此为准并快照）</div>' +
      '<div class="current-card-value"><span class="interval-big">' +
      mm(b.low_mm) + " ~ " + mm(b.high_mm) +
      '</span> <span class="unit">mm</span></div>' +
      '<div class="current-card-meta">' +
      (b.start_point || "") + " → " + (b.end_point || "") +
      " ｜ 宽 " + mm(b.width_mm) + " mm ｜ " +
      (b.sheet_code || "") + " v" + b.version_no + " ｜ " +
      (b.baseline_name || "") + "</div>";
  }

  var timer = null;
  function lookup() {
    var no = input.value.trim();
    if (!no) {
      card.classList.add("hidden");
      missing.classList.add("hidden");
      return;
    }
    fetch("/api/boards/" + encodeURIComponent(no) + "/current")
      .then(function (r) { return r.json().then(function (d) { return { status: r.status, d: d }; }); })
      .then(function (res) {
        if (res.status === 200 && res.d && res.d.ok) {
          renderBoard(res.d.board);
        } else {
          showMissing("该板号暂无现行合格区间，不能开单。请先在核尺页完成校核发布，或检查板号。");
        }
      })
      .catch(function () {
        showMissing("查询服务异常，请稍后重试或返回查尺页核对。");
      });
  }

  input.addEventListener("change", lookup);
  input.addEventListener("input", function () {
    clearTimeout(timer);
    timer = setTimeout(lookup, 350);
  });
})();
