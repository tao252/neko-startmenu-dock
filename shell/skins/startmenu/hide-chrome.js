// v0.2.0 —— 只做一件事：把"最小化 / 关闭"这类在浏览器模式里没有意义的按钮藏起来。
//
// 为什么只做这一件事：
//   页面里的最小化/关闭按钮是给 Electron 壳用的，走 window.electronAPI 之类；
//   在 Edge --app 窗口里点了什么都不做，反而像坏了。操作交给宿主托盘。
//   这里**不碰其它节点**：不删 DOM、不改文字、不改事件，只加 display:none。
//
// 实现要点：
//   - document_start 时页面还没渲染，先打一个 <style>；
//   - React 重渲染会把新按钮插进来，所以补一个便宜的 MutationObserver 只盯属性/节点新增，
//     只是再确认一次"命中类名的元素被隐藏"，不做任何结构改动。
(function () {
  "use strict";

  var MARK = "neko-startmenu-hide-chrome";
  // 真实页面里这几个按钮的常见识别方式（类名/属性/aria-label/title）
  var SELECTORS = [
    '[data-neko="window-minimize"]',
    '[data-neko="window-close"]',
    '[class*="window-minimize"]',
    '[class*="window-close"]',
    '[class*="minimize-button"]',
    '[class*="close-button"]',
    '[aria-label="最小化"]',
    '[aria-label="关闭"]',
    '[aria-label="Minimize"]',
    '[aria-label="Close"]',
    '[title="最小化"]',
    '[title="关闭"]'
  ];

  function injectStyle() {
    if (document.getElementById(MARK)) {
      return;
    }
    var style = document.createElement("style");
    style.id = MARK;
    // 用 !important 压过页面自己的样式；只影响命中的按钮
    style.textContent = SELECTORS.join(",") + "{display:none !important;visibility:hidden !important;}";
    (document.head || document.documentElement).appendChild(style);
  }

  function hideExisting() {
    // <style> 已经覆盖了后续渲染，这里只是兜住"内联 !important 更高"的极端情况
    for (var i = 0; i < SELECTORS.length; i += 1) {
      var nodes = document.querySelectorAll(SELECTORS[i]);
      for (var j = 0; j < nodes.length; j += 1) {
        nodes[j].setAttribute("data-neko-hidden", "1");
        nodes[j].style.setProperty("display", "none", "important");
      }
    }
  }

  function boot() {
    injectStyle();
    hideExisting();
    if (typeof MutationObserver === "function") {
      var observer = new MutationObserver(function () {
        hideExisting();
      });
      observer.observe(document.documentElement, { childList: true, subtree: true });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot, { once: true });
    injectStyle();                       // document_start：先把样式放进去，减少闪烁
  } else {
    boot();
  }
})();
