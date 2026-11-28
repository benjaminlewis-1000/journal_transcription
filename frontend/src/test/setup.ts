import "@testing-library/jest-dom/vitest";

// jsdom doesn't implement matchMedia or ResizeObserver, both of which
// Mantine's components touch (color scheme detection, popovers/tooltips).
window.matchMedia =
  window.matchMedia ||
  ((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  }));

class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
window.ResizeObserver = window.ResizeObserver || (ResizeObserverStub as unknown as typeof ResizeObserver);

// jsdom doesn't implement scrollIntoView either -- Mantine's Combobox
// (used by Select/MultiSelect) calls it on a timer after a selection to
// keep the active option visible.
Element.prototype.scrollIntoView = Element.prototype.scrollIntoView || (() => {});

// jsdom defines window.scrollTo but its implementation just logs "not
// implemented" -- @tanstack/react-virtual's useWindowVirtualizer calls it
// on mount/resize to keep its own measured scroll position in sync, so
// this needs a real (if no-op) override, not just a missing-function
// fallback.
window.scrollTo = (() => {}) as typeof window.scrollTo;
