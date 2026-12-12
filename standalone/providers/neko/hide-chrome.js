// v0.3.0 —— 猫娘 provider 的注入脚本（幂等 + 自证生效，见第 21 轮返修单 P1）
//
// 做三件事：
//   1. 在 <html> 上打 dataset.dockInjected = "1"（宿主/排查脚本据此确认注入生效）；
//   2. 把页面里的"最小化 / 关闭"这两个在 Dock 里没意义的按钮藏掉（只加 display:none，
//      不删 DOM、不改文字、不改事件）；
//   3. 页面加载完成后把 body 背景色和当前主题报给宿主（console + 宿主可读的
//      dataset.dockBg），用来证明皮肤真的生效，而不是靠肉眼猜。
//
// 幂等：任何重复注入都先看 dataset.dockInjected，已经做过就直接返回。
(function () {
  "use strict";

  var root = document.documentElement;
  if (!root) return;
  if (root.dataset.dockInjected === "1") return;
  root.dataset.dockInjected = "1";

  var MARK = "neko-dock-hide-chrome";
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
    if (document.getElementById(MARK)) return;
    var style = document.createElement("style");
    style.id = MARK;
    style.textContent = SELECTORS.join(",") + "{display:none !important;visibility:hidden !important;}";
    (document.head || document.documentElement).appendChild(style);
  }

  function hideExisting() {
    for (var i = 0; i < SELECTORS.length; i += 1) {
      var nodes = document.querySelectorAll(SELECTORS[i]);
      for (var j = 0; j < nodes.length; j += 1) {
        nodes[j].style.setProperty("display", "none", "important");
      }
    }
  }

  function report() {
    try {
      var bg = getComputedStyle(document.body || root).backgroundColor;
      var theme = root.dataset.dockTheme || "unknown";
      root.dataset.dockBg = bg;
      document.title = document.title;   // 触发宿主读 DocumentTitle（无害）
      // 给宿主和排查脚本一个明确的证据，不再靠肉眼认出"有没有换皮"
      console.info("[neko-dock] 皮肤注入完成 theme=" + theme + " body.background=" + bg);
    } catch (e) {
      /* 上报失败不影响页面 */
    }
  }

  function boot() {
    injectStyle();
    hideExisting();
    report();
    if (typeof MutationObserver === "function") {
      var observer = new MutationObserver(function () {
        hideExisting();
      });
      observer.observe(document.documentElement, { childList: true, subtree: true });
    }
  }

  if (document.readyState === "loading") {
    injectStyle();     // document_start：先把样式放进 <head>，减少白闪
    document.addEventListener("DOMContentLoaded", boot, { once: true });
  } else {
    boot();
  }
})();
