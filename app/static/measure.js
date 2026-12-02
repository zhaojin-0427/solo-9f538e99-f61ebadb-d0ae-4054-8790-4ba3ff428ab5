/* 核尺页交互：动态表格 + 试算 / 保存 / 校核 / 发布 + 报告渲染。
 * 所有用户内容通过 textContent / createElement 写入，避免 XSS。
 */
(function () {
  "use strict";

  var VERSION_ID = window.VERSION_ID || null;
  var VERSION_STATUS = window.VERSION_STATUS || null;

  var readingsBody = document.getElementById("readings-body");
  var boardsBody = document.getElementById("boards-body");
  var reportPanel = document.getElementById("report-panel");
  var reportMeta = document.getElementById("report-meta");
  var actionMessage = document.getElementById("action-message");

  // 核尺页在“未选择核尺单”的空态下没有表格/报告区，脚本直接退出。
  if (!readingsBody || !boardsBody || !reportPanel) return;

  function bind(id, handler) {
    var node = document.getElementById(id);
    if (node) node.addEventListener("click", handler);
  }

  // ---------------------------------------------------------------- utils
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function mm(v) {
    if (v === null || v === undefined) return "∞";
    return Number(v).toFixed(3);
  }

  function setMessage(text, kind) {
    if (!actionMessage) return;
    actionMessage.textContent = text || "";
    actionMessage.className = "action-message" + (kind ? " msg-" + kind : "");
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function badge(status) {
    var map = {
      ok: ["badge badge-ok", "合格"],
      unbounded: ["badge badge-warn", "无界 · 需补测"],
      too_wide: ["badge badge-warn", "过宽 · 需补测"],
      conflict: ["badge badge-danger", "冲突 · 整笔退回"]
    };
    var pair = map[status] || ["badge badge-muted", status || "—"];
    return '<span class="' + pair[0] + '">' + esc(pair[1]) + "</span>";
  }

  // ------------------------------------------------------------- row maps
  function readingRow(data) {
    data = data || {};
    var tr = el("tr", "reading-row");
    tr.appendChild(makeInput("inp inp-code", data.code || "", "R001", "读数编号"));
    tr.appendChild(makeInput("inp inp-a", data.point_a || "", "", "点A"));
    tr.appendChild(makeInput("inp inp-b", data.point_b || "", "", "点B"));

    var tdDir = el("td");
    var sel = el("select", "inp inp-dir");
    sel.setAttribute("aria-label", "方向");
    [["AB", "A → B"], ["BA", "B → A"]].forEach(function (opt) {
      var o = el("option", null, opt[1]);
      o.value = opt[0];
      if ((data.direction || "AB") === opt[0]) o.selected = true;
      sel.appendChild(o);
    });
    tdDir.appendChild(sel);
    tr.appendChild(tdDir);

    tr.appendChild(makeInput("inp inp-value", data.value_mm == null ? "" : data.value_mm, "", "读数毫米", "number", "0.001", "0"));
    tr.appendChild(makeInput("inp inp-error", data.error_mm == null ? "" : data.error_mm, "", "误差上限", "number", "0.001", "0"));

    var tdDel = el("td");
    var del = el("button", "btn btn-danger-ghost row-del", "删除");
    del.type = "button";
    tdDel.appendChild(del);
    tr.appendChild(tdDel);
    return tr;
  }

  function boardRow(data) {
    data = data || {};
    var tr = el("tr", "board-row");
    tr.appendChild(makeInput("inp inp-board-no", data.board_no || "", "", "板号"));
    tr.appendChild(makeInput("inp inp-start", data.start_point || "", "", "起点"));
    tr.appendChild(makeInput("inp inp-end", data.end_point || "", "", "终点"));
    tr.appendChild(makeInput("inp inp-allowed", data.allowed_width_mm == null ? "" : data.allowed_width_mm, "", "允许区间宽度", "number", "0.001", "0"));
    var tdDel = el("td");
    var del = el("button", "btn btn-danger-ghost row-del", "删除");
    del.type = "button";
    tdDel.appendChild(del);
    tr.appendChild(tdDel);
    return tr;
  }

  function makeInput(cls, value, placeholder, ariaLabel, type, step, min) {
    var td = el("td");
    var inp = el("input", cls);
    inp.value = value == null ? "" : String(value);
    if (placeholder) inp.setAttribute("placeholder", placeholder);
    if (ariaLabel) inp.setAttribute("aria-label", ariaLabel);
    if (type) inp.type = type;
    if (step) inp.step = step;
    if (min !== undefined) inp.min = min;
    td.appendChild(inp);
    return td;
  }

  bind("add-reading", function () {
    readingsBody.appendChild(readingRow());
  });
  bind("add-board", function () {
    boardsBody.appendChild(boardRow());
  });

  // 事件委托：删除行 / 冲突高亮由渲染控制
  document.addEventListener("click", function (ev) {
    var btn = ev.target.closest ? ev.target.closest(".row-del") : null;
    if (btn) {
      var tr = btn.closest("tr");
      if (tr) tr.remove();
    }
  });

  function collect() {
    var readings = [];
    readingsBody.querySelectorAll("tr.reading-row").forEach(function (tr) {
      readings.push({
        code: tr.querySelector(".inp-code").value.trim(),
        point_a: tr.querySelector(".inp-a").value.trim(),
        point_b: tr.querySelector(".inp-b").value.trim(),
        direction: tr.querySelector(".inp-dir").value,
        value_mm: tr.querySelector(".inp-value").value,
        error_mm: tr.querySelector(".inp-error").value
      });
    });
    var boards = [];
    boardsBody.querySelectorAll("tr.board-row").forEach(function (tr) {
      boards.push({
        board_no: tr.querySelector(".inp-board-no").value.trim(),
        start_point: tr.querySelector(".inp-start").value.trim(),
        end_point: tr.querySelector(".inp-end").value.trim(),
        allowed_width_mm: tr.querySelector(".inp-allowed").value
      });
    });
    return { readings: readings, boards: boards };
  }

  // ------------------------------------------------------------- API
  function postJSON(url, body) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    }).then(function (res) {
      return res.json().catch(function () { return null; }).then(function (data) {
        return { status: res.status, ok: res.ok, data: data };
      });
    });
  }

  function apiError(r, fallback) {
    if (r && r.data && r.data.error) return r.data.error;
    if (r && r.data && r.data.errors && r.data.errors.length) return r.data.errors.join("；");
    return fallback;
  }

  // 并发冲突（409 状态已变 / 423 同版本被占用）：提示量尺员刷新或重试，
  // 绝不继续用本地表格覆盖服务端已发布 / 已校核的内容。
  function handleConflict(r) {
    var code = r.data && r.data.error_code;
    var msg = apiError(r, "该草稿已被另一页面改动，请刷新页面后重试。");
    if (r.status === 423 || code === "version_locked") {
      setMessage(msg, "warn");
    } else {
      setMessage(msg + " 页面将自动刷新到最新状态…", "warn");
      setTimeout(function () { window.location.reload(); }, 1800);
    }
  }

  function showErrors(errors) {
    var html = '<div class="banner banner-danger"><strong>录入校验未通过：</strong><ul class="error-list">';
    (errors || ["未知错误"]).forEach(function (e) { html += "<li>" + esc(e) + "</li>"; });
    html += "</ul></div>";
    reportPanel.innerHTML = html;
    reportMeta.textContent = "录入有误";
    setMessage("请先修正标红 / 列出的录入问题。", "error");
  }

  // ------------------------------------------------------------- 报告渲染
  function highlightConflictCodes(codes) {
    var set = {};
    (codes || []).forEach(function (c) { set[c] = true; });
    readingsBody.querySelectorAll("tr.reading-row").forEach(function (tr) {
      var code = tr.querySelector(".inp-code").value.trim();
      tr.classList.toggle("row-conflict", !!set[code]);
    });
  }

  function clearConflictHighlight() {
    readingsBody.querySelectorAll("tr.reading-row.row-conflict").forEach(function (tr) {
      tr.classList.remove("row-conflict");
    });
  }

  function renderAnalysis(a, metaText) {
    clearConflictHighlight();
    reportMeta.textContent = metaText || "试算 / 校核结果";
    var html = "";

    if (a.conflict) {
      var c = a.conflict;
      highlightConflictCodes(c.codes);
      html += '<div class="conflict-box">';
      html += "<h3>⚠ 读数冲突：以下 " + c.codes.length + " 条读数无法同时成立，整笔退回</h3>";
      html += '<p>差分约束图中检出负环（环权和 ' + mm(c.cycle_weight_mm, 6) + " mm）。请核对这些读数的点对、方向与误差上限，修正后重新校核。</p>";
      html += '<div class="conflict-codes">';
      c.codes.forEach(function (code) {
        html += '<span class="conflict-code">' + esc(code) + "</span>";
      });
      html += "</div>";
      if (c.edges && c.edges.length) {
        html += '<table class="grid conflict-edges"><thead><tr><th>读数编号</th><th>约束边（差分方向）</th><th>权值 mm</th></tr></thead><tbody>';
        c.edges.forEach(function (e) {
          html += "<tr><td class=\"mono\">" + esc(e.code) + "</td>" +
            "<td>" + esc(e.from_point) + " → " + esc(e.to_point) + "</td>" +
            "<td class=\"interval\">" + mm(e.weight_mm, 3) + "</td></tr>";
        });
        html += "</tbody></table>";
      }
      html += "</div>";
    }

    var boards = a.boards || [];
    var nOk = boards.filter(function (b) { return b.status === "ok"; }).length;
    var nWarn = boards.filter(function (b) { return b.status === "unbounded" || b.status === "too_wide"; }).length;
    var nConflict = boards.filter(function (b) { return b.status === "conflict"; }).length;

    html += '<div class="report-summary">';
    html += '<span class="report-pill ' + (a.conflict ? "danger" : (nWarn ? "warn" : "ok")) + '">共 ' + boards.length + " 块板</span>";
    html += '<span class="report-pill ok">合格 ' + nOk + "</span>";
    if (nWarn) html += '<span class="report-pill warn">需补测 ' + nWarn + "</span>";
    if (nConflict) html += '<span class="report-pill danger">冲突退回 ' + nConflict + "</span>";
    html += "</div>";

    html += '<div class="table-wrap"><table class="grid report-table"><thead><tr>' +
      "<th>板号</th><th>起止点</th><th>最窄区间 (mm)</th><th>区间宽</th><th>允许宽度</th><th>判定</th><th>说明</th>" +
      "</tr></thead><tbody>";
    boards.forEach(function (b) {
      var range;
      if (b.status === "unbounded") {
        range = '<span class="interval" style="color:var(--amber)">无界（−∞ ~ +∞）</span>';
      } else if (b.status === "conflict") {
        range = '<span class="muted">—</span>';
      } else {
        range = '<strong class="interval">' + mm(b.low_mm) + " ~ " + mm(b.high_mm) + "</strong>";
      }
      html += "<tr>" +
        '<td class="board-no">' + esc(b.board_no) + "</td>" +
        "<td class=\"nowrap\">" + esc(b.start_point) + " → " + esc(b.end_point) + "</td>" +
        '<td class="interval-cell">' + range + "</td>" +
        "<td>" + (b.width_mm == null ? "—" : mm(b.width_mm)) + "</td>" +
        "<td>" + mm(b.allowed_width_mm) + "</td>" +
        "<td>" + badge(b.status) + "</td>" +
        '<td class="muted small">' + esc(b.reason || "") + "</td>" +
        "</tr>";
    });
    html += "</tbody></table></div>";

    reportPanel.innerHTML = html;
    return { nOk: nOk, nWarn: nWarn, conflict: !!a.conflict };
  }

  // ------------------------------------------------------------- actions
  function doPreview(silent) {
    var payload = collect();
    return postJSON("/api/preview", payload).then(function (r) {
      if (!r.ok || !r.data || !r.data.ok) {
        showErrors(r.data && r.data.errors);
        return null;
      }
      var summary = renderAnalysis(r.data.analysis, "实时试算结果（未保存落痕）");
      if (!silent) {
        if (summary.conflict) setMessage("试算发现读数冲突，整笔无法成立。", "error");
        else if (summary.nWarn) setMessage("有板无界或过宽，请补测后再校核发布。", "error");
        else setMessage("试算通过：所有板的最窄区间均满足允许宽度。", "ok");
      }
      return r.data.analysis;
    }).catch(function () {
      setMessage("网络或服务器错误，试算失败。", "error");
    });
  }

  function saveThen(action) {
    var payload = collect();
    return postJSON("/api/versions/" + VERSION_ID + "/save", payload).then(function (r) {
      if (!r.ok || !r.data || !r.data.ok) {
        if (r.status === 409 || r.status === 423) {
          handleConflict(r);
        } else {
          showErrors(r.data && r.data.errors);
        }
        // 返回 null，让后续校核 / 发布链显式中止，不再发出叠加请求。
        return null;
      }
      return action();
    });
  }

  bind("btn-preview", function () {
    setMessage("正在试算…", "info");
    doPreview(false);
  });

  bind("btn-save", function () {
    setMessage("正在保存…", "info");
    var payload = collect();
    postJSON("/api/versions/" + VERSION_ID + "/save", payload).then(function (r) {
      if (!r.ok || !r.data || !r.data.ok) {
        if (r.status === 409 || r.status === 423) {
          handleConflict(r);
        } else {
          showErrors(r.data && r.data.errors);
        }
        return;
      }
      setMessage(
        "草稿已保存（读数 " + r.data.saved_readings + " 条、板 " + r.data.saved_boards +
        " 块）；旧校核结论已撤下，需重新校核整份新稿。",
        "ok"
      );
    }).catch(function () { setMessage("保存失败：网络或服务器错误。", "error"); });
  });

  bind("btn-check", function () {
    if (!VERSION_ID) return;
    setMessage("正在保存并提交校核…", "info");
    saveThen(function () {
      return postJSON("/api/versions/" + VERSION_ID + "/check", {}).then(function (r) {
        if (!r.ok || !r.data) {
          if (r.status === 409 || r.status === 423) {
            handleConflict(r);
          } else {
            showErrors(r.data && r.data.errors);
          }
          return;
        }
        var s = renderAnalysis(r.data.analysis, "校核结果已落痕（" + new Date().toLocaleString() + "）");
        if (r.data.check_status === "conflict") {
          setMessage("校核未通过：读数冲突，已整笔退回并列出冲突编号。", "error");
        } else if (r.data.check_status === "issues") {
          setMessage("校核未通过：存在无界 / 过宽板，请补测。", "error");
        } else {
          setMessage("校核通过：全部板区间合格，可以发布现行。", "ok");
        }
      });
    }).then(function (chainResult) {
      // saveThen 在保存被并发拒绝时解析为 null，校核请求不会发出。
      if (chainResult === null) setMessage("校核未执行：保存被并发操作拒绝，请按提示处理后重试。", "warn");
    });
  });

  bind("btn-publish", function () {
    if (!VERSION_ID) return;
    if (!window.confirm("确认发布该版本为木工可见的现行区间？\n发布时会重新求解；冲突或补测未完成将被拒绝。")) return;
    setMessage("正在保存并发布…", "info");
    saveThen(function () {
      return postJSON("/api/versions/" + VERSION_ID + "/publish", {}).then(function (r) {
        if (r.data && r.data.analysis) {
          renderAnalysis(r.data.analysis, "发布校验结果");
        }
        if (!r.ok || !r.data || !r.data.ok) {
          if (r.status === 409 && r.data && r.data.error_code === "version_conflict") {
            handleConflict(r);
          } else if (r.status === 423 || (r.data && r.data.error_code === "version_locked")) {
            handleConflict(r);
          } else if (r.status === 409) {
            setMessage("发布被拒绝：读数冲突，整笔退回。", "error");
          } else if (r.status === 422) {
            setMessage("发布被拒绝：存在无界或过宽板，请补测并重新校核整份新稿。", "error");
          } else {
            showErrors(r.data && r.data.errors);
          }
          return;
        }
        setMessage("发布成功！木工查尺与新开领用单已切换到本版本，页面即将刷新…", "ok");
        setTimeout(function () { window.location.reload(); }, 1400);
      });
    });
  });

  // ------------------------------------------------------------- initial
  var initialScript = document.getElementById("initial-report");
  var initialReport = null;
  try {
    initialReport = JSON.parse(initialScript.textContent || "null");
  } catch (e) { initialReport = null; }

  if (initialReport) {
    renderAnalysis(initialReport, "上次校核 / 发布报告");
  } else if (VERSION_STATUS === "draft" && VERSION_ID) {
    // 草稿打开即按当前表格自动试算，给量尺员即时反馈；
    // 全新空单（没有任何行）时保留引导文案，不弹校验错误。
    var initial = collect();
    if (initial.readings.length > 0 && initial.boards.length > 0) {
      doPreview(true).then(function (a) {
        if (a) reportMeta.textContent = "按当前表格的实时试算（未提交校核）";
      });
    }
  } else {
    reportPanel.innerHTML = '<p class="muted">暂无报告数据。</p>';
  }
})();
