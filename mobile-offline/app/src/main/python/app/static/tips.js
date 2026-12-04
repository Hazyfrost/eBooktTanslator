/* Keep hover/focus tips inside the visible window.
 *
 * The stylesheet places .tipcard absolutely (right aligned to its label). In a
 * narrow side panel near the window edge -- e.g. the "说明" panel on the
 * connection page -- that pushes the card partly off-screen. This module
 * measures the card and pins it with fixed coordinates clamped to the viewport.
 */
(function () {
  const MARGIN = 8;

  function place(wrap) {
    const card = wrap.querySelector(".tipcard");
    if (!card) return null;
    const vw = window.innerWidth || document.documentElement.clientWidth || 0;
    const vh = window.innerHeight || document.documentElement.clientHeight || 0;
    if (!vw || !vh) return null;
    const width = Math.min(460, Math.max(280, vw - MARGIN * 2));
    const wrapRect = wrap.getBoundingClientRect();
    const previousDisplay = card.style.display;
    card.style.position = "fixed";
    card.style.right = "auto";
    card.style.width = width + "px";
    card.style.maxWidth = "none";
    card.style.maxHeight = Math.max(120, vh - MARGIN * 2) + "px";
    card.style.visibility = "hidden";
    card.style.display = "block";
    const height = Math.min(card.offsetHeight, vh - MARGIN * 2);
    let left = wrapRect.right - width;
    left = Math.max(MARGIN, Math.min(left, vw - width - MARGIN));
    let top = wrapRect.bottom + 6;
    if (top + height > vh - MARGIN) top = Math.max(MARGIN, wrapRect.top - height - 6);
    card.style.left = Math.round(left) + "px";
    card.style.top = Math.round(top) + "px";
    card.style.visibility = "";
    if (previousDisplay) card.style.display = previousDisplay;
    else card.style.removeProperty("display");
    return { left: left, top: top, width: width, height: height,
             vw: vw, vh: vh };
  }

  function visible(wrap) {
    const card = wrap.querySelector(".tipcard");
    if (!card) return false;
    return wrap.matches(":hover") || wrap.contains(document.activeElement)
      || wrap.classList.contains("force-open");
  }

  function placeAll(root) {
    (root || document).querySelectorAll(".tipwrap").forEach((wrap) => {
      if (visible(wrap)) place(wrap);
    });
  }

  function bind(wrap) {
    if (!wrap || wrap.dataset.tipBound === "1") return;
    wrap.dataset.tipBound = "1";
    ["mouseenter", "focusin", "touchstart", "click"].forEach((event) =>
      wrap.addEventListener(event, () => place(wrap), { passive: true }));
    if (window.MutationObserver) {
      new MutationObserver(() => {
        if (wrap.classList.contains("force-open")) place(wrap);
      }).observe(wrap, { attributes: true, attributeFilter: ["class"] });
    }
  }

  window.addEventListener("resize", () => placeAll(), { passive: true });
  window.addEventListener("scroll", () => placeAll(), { passive: true, capture: true });
  window.ETTips = { place: place, placeAll: placeAll, bind: bind };
})();
