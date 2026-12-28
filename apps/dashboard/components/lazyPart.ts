import { Component, createElement, useState, type ComponentType, type ReactNode } from "react";

/** "Loading…" while a part's code arrives: in its place (a tab, a wizard
 * step), or as a small note floating at the bottom of the screen (a
 * drawer or dialog, which opens over the page). */
export function PartLoading({ floating = false }: { floating?: boolean }) {
  return createElement("div", { className: floating ? "lazy-part-note floating" : "card-glass lazy-part-note", role: "status" }, "Loading…");
}

type BoundaryProps = {
  floating: boolean;
  onRetry: () => Promise<boolean>;
  onClose?: () => void;
  children?: ReactNode;
};
type BoundaryState = { failed: boolean; fetchFailed: boolean; trying: boolean; dismissed: boolean };

/** A failed download of a part's code (a dropped link, or a release newer
 * than the page, whose old files are gone) -- as opposed to a bug while
 * drawing the part, which a new fetch won't mend. Webpack names it
 * ChunkLoadError; Turbopack says "Failed to load chunk"; a browser's own
 * import() failure says "dynamically imported module" (Chrome, Firefox) or
 * "Importing a module script failed" (Safari). */
export function isFetchFailure(error: unknown): boolean {
  const e = error as { name?: unknown; message?: unknown } | null;
  const name = typeof e?.name === "string" ? e.name : "";
  const message = typeof e?.message === "string" ? e.message : String(error ?? "");
  return (
    name === "ChunkLoadError" ||
    /fail(ed)? to load (css )?chunk|loading (css )?chunk .* failed|dynamically imported module|importing a module script failed/i.test(message)
  );
}

/** Keeps a part whose code couldn't be fetched (a dropped link, or a
 * release newer than the page) from taking the whole page down: without
 * it the error reaches app/error.tsx, which unmounts the case and its
 * unsaved changes (review M2). It shows "Couldn't load" in the part's
 * place and fetches the code again on Try again. A bug while drawing the
 * part (not a failed fetch) says so instead: the connection isn't the
 * problem, a reload is what mends it (re-check R2). A floating note -- a
 * drawer or dialog that failed -- can be closed, as the part itself could
 * (its onClose), since Try again may never work after a deploy removed the
 * old file (re-check R1). React still logs the error to the console. */
class PartBoundary extends Component<BoundaryProps, BoundaryState> {
  state: BoundaryState = { failed: false, fetchFailed: false, trying: false, dismissed: false };

  static getDerivedStateFromError(error: unknown): Partial<BoundaryState> {
    return { failed: true, fetchFailed: isFetchFailure(error), dismissed: false };
  }

  retry = () => {
    this.setState({ trying: true });
    void this.props.onRetry().then((ok) => this.setState({ trying: false, failed: !ok }));
  };

  close = () => {
    this.setState({ dismissed: true });
    this.props.onClose?.();
  };

  render() {
    if (!this.state.failed) return this.props.children ?? null;
    const { trying, fetchFailed, dismissed } = this.state;
    const { floating, onClose } = this.props;
    if (dismissed) return null;
    const small = { fontSize: 11, padding: "4px 12px" };
    return createElement(
      "div",
      { className: floating ? "lazy-part-note floating" : "card-glass lazy-part-note", role: "alert" },
      createElement(
        "span",
        null,
        fetchFailed
          ? "Couldn't load this part of the page (check the connection). Nothing else on the page is lost."
          : "This part of the page hit an error. Save your other changes, then reload the page.",
      ),
      createElement(
        "button",
        { type: "button", className: "btn-secondary-modern", onClick: this.retry, disabled: trying, style: small },
        trying ? "Trying…" : "Try again",
      ),
      floating && onClose
        ? createElement("button", { type: "button", className: "btn-secondary-modern", onClick: this.close, style: small }, "Close")
        : null,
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
    // A drawer or dialog closes as it would itself (all of them take one).
    const own = (props as { onClose?: unknown }).onClose;
    const onClose = floating && typeof own === "function" ? (own as () => void) : undefined;
    return createElement(PartBoundary, { floating, onRetry, onClose }, createElement(Shown, props));
  }
  /** Fetches the code (once the page has settled, say). A failure is left
   * for the part to meet, and show, when it is opened. */
  const prefetch = () => fetchReady().then(() => undefined, () => undefined);
  return Object.assign(Part, { prefetch });
}
