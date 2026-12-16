// Infinite scroll for a grid of card tiles: the Cards page and the deck builder's search
// (asked for by the user, 2026-11-30 and 2026-12-15). The server still sends one page of cards
// with a Next link in #pager; this hides the pager, and when the status line under the grid
// comes within a screen of view it fetches the page Next points to, moves its tiles onto this
// grid and keeps its pager (the new Next link, or none after the last page). Reusing the
// ordinary page means no extra route or template, and the pager still works without JavaScript.
// onAdded(tiles), if given, is called with each batch of new tiles.
function infiniteScroll(grid, onAdded) {
  let pager = document.getElementById("pager");
  if (!pager || !("IntersectionObserver" in window)) return;
  // The status line is what's watched: a hidden pager never counts as on screen.
  const status = document.createElement("p");
  status.className = "small muted scroll-status";
  status.setAttribute("aria-live", "polite");
  pager.before(status);
  pager.hidden = true;
  // Scrolled past the list (a phone jumping to the deck below it): adding tiles now would push
  // what the person is looking at down the page. Scrolling back up loads them.
  const passed = () => status.getBoundingClientRect().bottom < 0;
  let loading = false;
  const loadMore = async () => {
    const next = pager && pager.querySelector('a[rel="next"]');
    if (loading || !next) return;
    loading = true;
    status.textContent = "Loading more cards…";
    try {
      const response = await fetch(next.href, { credentials: "same-origin" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      if (!passed()) {
        const tiles = [...page.querySelectorAll(`#${grid.id} > .tile`)];
        grid.append(...tiles);
        if (onAdded) onAdded(tiles);
        const newPager = page.getElementById("pager");
        if (newPager) { newPager.hidden = true; pager.replaceWith(newPager); pager = newPager; }
        else { pager.remove(); pager = null; observer.disconnect(); }
      }
      status.textContent = "";
    } catch (error) {
      // Show the Next link again so the list can still be paged by hand.
      status.textContent = "Couldn't load more cards. Use Next below.";
      pager.hidden = false;
      observer.disconnect();
    }
    loading = false;
    // On a tall screen the status line may still be in view, which fires no new event.
    if (pager && pager.hidden && !passed() && status.getBoundingClientRect().top < window.innerHeight * 2) loadMore();
  };
  const observer = new IntersectionObserver((entries) => {
    if (entries.some((e) => e.isIntersecting)) loadMore();
  }, { rootMargin: "0px 0px 100% 0px" });
  observer.observe(status);
}
