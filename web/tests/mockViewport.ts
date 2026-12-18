import {vi} from "vitest";

export function mockViewport(scrollHeight = 600) {
  vi.stubGlobal("IntersectionObserver", class {observe() {} disconnect() {}});
  vi.stubGlobal("ResizeObserver", class {observe() {} unobserve() {} disconnect() {}});
  vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(scrollHeight);
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(600);
  Object.defineProperty(HTMLElement.prototype, "scrollTo", {
    configurable: true,
    value(this: HTMLElement, options: ScrollToOptions) {
      this.scrollTop = Math.max(0, Math.min(options.top ?? 0, this.scrollHeight - this.offsetHeight));
      this.dispatchEvent(new Event("scroll"));
    },
  });
}
