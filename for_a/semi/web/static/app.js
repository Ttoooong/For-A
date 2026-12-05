/* for-a 半导体产业情报看板 —— 最小化的原生 JS。
 *
 * 页面内容全部由服务端渲染，脚本只做三件事：
 *   1. 每 60 秒自动刷新页面（倒计时显示在顶栏）；
 *   2. 顶部「刷新数据」按钮：调 /api/refresh 触发一轮采集；
 *   3. 价格页的传导映射表：切换指标 + 客户端过滤。
 */

(function () {
  "use strict";

  /* 判断当前页面层级，用于生成正确的相对链接。
   * /price.html → depth=0，/company/xxx.html → depth=1。
   */
  function basePath() {
    var p = window.location.pathname;
    if (p.indexOf("/company/") >= 0 || p.indexOf("/report/") >= 0) {
      return "../";
    }
    return "./";
  }

  function postJSON(url) {
    return fetch(url, { method: "POST", headers: { Accept: "application/json" } })
      .then(function (resp) {
        return resp.json().then(function (body) {
          return { ok: resp.ok, body: body };
        });
      });
  }

  /* ---------- 自动刷新 ---------- */

  var REFRESH_SECONDS = 60;
  var countdown = REFRESH_SECONDS;

  function initAutoRefresh() {
    var el = document.getElementById("auto-refresh-countdown");
    if (!el) {
      return;
    }
    setInterval(function () {
      countdown--;
      if (countdown <= 0) {
        el.textContent = "刷新中…";
        window.location.reload();
        return;
      }
      el.textContent = countdown + "s 后刷新";
    }, 1000);
  }

  /* ---------- 刷新按钮 ---------- */

  function initRefresh() {
    var btn = document.getElementById("refresh-btn");
    var hint = document.getElementById("refresh-hint");
    if (!btn) {
      return;
    }
    btn.addEventListener("click", function () {
      btn.disabled = true;
      if (hint) {
        hint.textContent = "采集中…";
      }
      postJSON("/api/refresh")
        .then(function (result) {
          if (!hint) {
            return;
          }
          if (!result.ok) {
            hint.textContent = result.body.message || "启动失败";
            return;
          }
          hint.textContent = "已启动 " + (result.body.run_id || "刷新");
          /* 刷新成功后重置倒计时 */
          countdown = REFRESH_SECONDS;
        })
        .catch(function (err) {
          if (hint) {
            hint.textContent = "请求失败: " + err;
          }
        })
        .finally(function () {
          btn.disabled = false;
        });
    });
  }

  /* ---------- 传导映射表 ---------- */

  var LINKAGE_ORDER = ["beneficiary", "exposure", "benchmark", "cost_bearer"];

  function escapeHTML(text) {
    return String(text == null ? "" : text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function linkageRows(rows) {
    return rows
      .slice()
      .sort(function (a, b) {
        var oa = LINKAGE_ORDER.indexOf(a.linkage);
        var ob = LINKAGE_ORDER.indexOf(b.linkage);
        if (oa !== ob) {
          return (oa < 0 ? 99 : oa) - (ob < 0 ? 99 : ob);
        }
        return (b.sensitivity || 0) - (a.sensitivity || 0);
      });
  }

  function renderLinkage(rows, keyword) {
    var body = document.querySelector("[data-linkage-body]");
    if (!body) {
      return;
    }
    var filtered = rows;
    if (keyword) {
      var needle = keyword.toLowerCase();
      filtered = rows.filter(function (row) {
        return (
          String(row.company_name || "").toLowerCase().indexOf(needle) >= 0 ||
          String(row.company_code || "").toLowerCase().indexOf(needle) >= 0 ||
          String(row.rationale || "").toLowerCase().indexOf(needle) >= 0 ||
          String(row.linkage_label || "").toLowerCase().indexOf(needle) >= 0
        );
      });
    }
    if (!filtered.length) {
      body.innerHTML =
        '<tr><td colspan="7" class="muted">没有匹配的公司。</td></tr>';
    } else {
      body.innerHTML = filtered
        .map(function (row) {
          return (
            "<tr>" +
            '<td><span class="linkage linkage-' +
            escapeHTML(row.linkage) +
            '">' +
            escapeHTML(row.linkage_label) +
            "</span></td>" +
            '<td class="c-name"><a href="' + basePath() + 'company/' +
            encodeURIComponent(row.company_code) +
            '">' +
            escapeHTML(row.company_name) +
            "</a></td>" +
            '<td class="c-dim">' +
            escapeHTML(row.company_code) +
            "</td>" +
            '<td class="c-dim">' +
            escapeHTML(row.market) +
            "</td>" +
            '<td class="c-dim">' +
            escapeHTML(row.segment_name) +
            "</td>" +
            '<td class="c-num">' +
            Number(row.sensitivity || 0).toFixed(2) +
            "</td>" +
            '<td class="c-dim">' +
            escapeHTML(row.rationale) +
            "</td>" +
            "</tr>"
          );
        })
        .join("");
    }
    var counter = document.querySelector("[data-linkage-count]");
    if (counter) {
      counter.textContent =
        "显示 " + filtered.length + " / " + rows.length + " 家";
    }
  }

  function initLinkage() {
    var select = document.querySelector("[data-linkage-select]");
    var filter = document.querySelector("[data-linkage-filter]");
    if (!select) {
      return;
    }
    var current = [];

    function load() {
      var code = select.value;
      if (!code) {
        return;
      }
      fetch("/api/prices/linkage?indicator=" + encodeURIComponent(code), {
        headers: { Accept: "application/json" },
      })
        .then(function (resp) {
          return resp.json();
        })
        .then(function (body) {
          current = linkageRows(body.linkage || []);
          renderLinkage(current, filter ? filter.value.trim() : "");
        })
        .catch(function () {
          current = [];
          renderLinkage(current, "");
        });
    }

    select.addEventListener("change", load);
    if (filter) {
      filter.addEventListener("input", function () {
        renderLinkage(current, filter.value.trim());
      });
    }
    load();
  }

  document.addEventListener("DOMContentLoaded", function () {
    initAutoRefresh();
    initRefresh();
    initLinkage();
  });
})();
