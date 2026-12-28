import { createElement, useState, type ComponentType } from "react";

/** A part of a page whose code loads later (a next/dynamic component,
 * `Lazy`), drawn at once when that code is already here.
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
 * exactly as before. */
export function lazyPart<P extends object>(
  Lazy: ComponentType<P>,
  load: () => Promise<ComponentType<P>>,
): ComponentType<P> & { prefetch: () => Promise<void> } {
  let ready: ComponentType<P> | null = null;
  function Part(props: P) {
    const [Shown] = useState<ComponentType<P>>(() => ready ?? Lazy);
    return createElement(Shown, props);
  }
  /** Fetches the code (once the page has settled, say). A failure is left
   * for `Lazy` to meet, and show, when the part is opened. */
  const prefetch = () =>
    load().then(
      (C) => {
        ready = C;
      },
      () => undefined,
    );
  return Object.assign(Part, { prefetch });
}
