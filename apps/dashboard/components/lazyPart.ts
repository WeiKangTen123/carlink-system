import { Component, createElement, useState, type ComponentType, type ReactNode } from "react";

/** "Loading…" while a part's code arrives: in its place (a tab, a wizard
 * step), or as a small note floating at the bottom of the screen (a
 * drawer or dialog, which opens over the page). */
export function PartLoading({ floating = false }: { floating?: boolean }) {
  return createElement("div", { className: floating ? "lazy-part-note floating" : "card-glass lazy-part-note", role: "status" }, "Loading…");
}

type BoundaryProps = { floating: boolean; onRetry: () => Promise<boolean>; children?: ReactNode };

/** Keeps a part whose code couldn't be fetched (a dropped link, or a
 * release newer than the page) from taking the whole page down: without
 * it the error reaches app/error.tsx, which unmounts the case and its
 * unsaved changes (review M2). It shows "Couldn't load" in the part's
 * place and fetches the code again on Try again. */
class PartBoundary extends Component<BoundaryProps, { failed: boolean; trying: boolean }> {
  state = { failed: false, trying: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  retry = () => {
    this.setState({ trying: true });
    void this.props.onRetry().then((ok) => this.setState({ trying: false, failed: !ok }));
  };

  render() {
    if (!this.state.failed) return this.props.children ?? null;
    const { trying } = this.state;
    return createElement(
      "div",
      { className: this.props.floating ? "lazy-part-note floating" : "card-glass lazy-part-note", role: "alert" },
      createElement("span", null, "Couldn't load this part of the page (check the connection). Nothing else on the page is lost."),
      createElement(
        "button",
        { type: "button", className: "btn-secondary-modern", onClick: this.retry, disabled: trying, style: { fontSize: 11, padding: "4px 12px" } },
        trying ? "Trying…" : "Try again",
      ),
    );
  }
}

/** A part of a page whose code loads later (a next/dynamic component,
 * `Lazy`), drawn at once when that code is already here, and kept to
 * itself when it can't be fetched.
 *
 * next/dynamic shows its `loading` placeholder on every first mount, for a
 * moment even when the code was fetched long before (React.lazy always
 * waits once): a tab or a wizard step would flash "Loading…", and whatever
 * reads the page straight after the click would find the placeholder.
 * `load` fetches the same module (one shared chunk); once it has, a part
 * mounted after that is the component itself.
 *
 * Which of the two a part is gets decided once, when it mounts: swapping a
 * mounted part for the other would remount it and lose what it holds. The
 * server never prefetches, so it (and the hydration after it) draws `Lazy`
 * exactly as before; the boundary adds no markup.
 *
 * A failed fetch stops at PartBoundary. Its Try again fetches through
 * `load` (React.lazy keeps a failure for good, so `Lazy` itself can't be
 * asked again) and, once that works, draws the component itself.
 * `floating`: the "Couldn't load" note floats (a drawer or dialog). */
export function lazyPart<P extends object>(
  Lazy: ComponentType<P>,
  load: () => Promise<ComponentType<P>>,
  { floating = false }: { floating?: boolean } = {},
): ComponentType<P> & { prefetch: () => Promise<void> } {
  let ready: ComponentType<P> | null = null;
  const fetchReady = () =>
    load().then((C) => {
      ready = C;
      return C;
    });
  function Part(props: P) {
    const [Shown, setShown] = useState<ComponentType<P>>(() => ready ?? Lazy);
    const onRetry = () =>
      fetchReady().then(
        (C) => {
          setShown(() => C);
          return true;
        },
        () => false,
      );
    return createElement(PartBoundary, { floating, onRetry }, createElement(Shown, props));
  }
  /** Fetches the code (once the page has settled, say). A failure is left
   * for the part to meet, and show, when it is opened. */
  const prefetch = () => fetchReady().then(() => undefined, () => undefined);
  return Object.assign(Part, { prefetch });
}
