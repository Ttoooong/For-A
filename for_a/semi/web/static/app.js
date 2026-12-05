/* 半导体看板前端脚本 —— 纯 JS，无外部依赖 */
(function () {
  "use strict";
  // 导航栏高亮当前页
  var path = window.location.pathname;
  var links = document.querySelectorAll(".nav-links a");
  links.forEach(function (link) {
    var dataPath = link.getAttribute("data-path");
    if (dataPath === path) {
      link.classList.add("active");
    }
  });

  // 价格页品种选择器：支持回车跳转
  var varietyInput = document.getElementById("variety-input");
  if (varietyInput) {
    varietyInput.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && varietyInput.value.trim()) {
        window.location.href = "/price?variety=" + encodeURIComponent(varietyInput.value.trim());
      }
    });
  }
})();
