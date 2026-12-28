"use client";

import { useEffect, useRef, useState } from "react";

// How near the screen (or the visible part of a scrolling strip) a thumbnail
// must be before its file is asked for.
const NEAR = "200px";
// afterPageSettles: the longest wait for the page's preloads (a stalled one
// must not hold the photos back for ever), the longest wait for a quiet
// moment, and the wait where the browser has no requestIdleCallback (Safari).
const SETTLED_PRELOADS_MAX_MS = 30000;
const SETTLED_IDLE_MAX_MS = 2000;
const SETTLED_FALLBACK_MS = 500;

/** Calls `run` once the page has settled: the window's "load" (its scripts,
 * styles and images), then every file it preloads (on a case page the 3D
 * model, which "load" doesn't wait for: measured, load at 5 s and the model
 * at 16 s on Slow 4G), then a quiet moment. Returns a function that cancels
 * it. */
export function afterPageSettles(run: () => void): () => void {
  const undo: (() => void)[] = [];
  let ran = false;
  const once = () => {
    if (ran) return;
    ran = true;
    run();
  };
  const idle = () => {
    if (typeof window.requestIdleCallback === "function") {
      const id = window.requestIdleCallback(once, { timeout: SETTLED_IDLE_MAX_MS });
      undo.push(() => window.cancelIdleCallback?.(id));
    } else {
      const t = setTimeout(once, SETTLED_FALLBACK_MS);
      undo.push(() => clearTimeout(t));
    }
  };
  const preloads = () => {
    // Still coming: no Resource Timing entry yet (one is added as it arrives).
    const pending = [...document.querySelectorAll<HTMLLinkElement>('link[rel="preload"]')].filter(
      (l) => performance.getEntriesByName(l.href).length === 0,
    );
    if (pending.length === 0) return idle();
    let left = pending.length;
    const arrived = () => {
      left -= 1;
      if (left === 0) {
        clearTimeout(cap);
        idle();
      }
    };
    const cap = setTimeout(() => {
      left = -1;
      idle();
    }, SETTLED_PRELOADS_MAX_MS);
    for (const l of pending) {
      l.addEventListener("load", arrived, { once: true });
      l.addEventListener("error", arrived, { once: true });
    }
    undo.push(() => {
      clearTimeout(cap);
      for (const l of pending) {
        l.removeEventListener("load", arrived);
        l.removeEventListener("error", arrived);
      }
    });
  };
  if (document.readyState === "complete") preloads();
  else {
    window.addEventListener("load", preloads, { once: true });
    undo.push(() => window.removeEventListener("load", preloads));
  }
  return () => undo.forEach((u) => u());
}

/** A small photo that asks for its file only once the page is interactive
 * AND the photo is on screen or close to it (QA-G12-4).
 *
 * The browser's own loading="lazy" is not enough on a slow link: it starts
 * every image within 1250-2500 px of the screen as soon as the HTML is laid
 * out. On a case page that was about 30 thumbnails (the damage map's photo
 * strip), and over HTTP/1.1 (6 connections) they queued ahead of a small
 * script React needed, so a first click on a slow phone link worked only
 * after about 9.5 s instead of about 5 s. Until the photo is near, an empty
 * box of the same size (class "lazy-thumb-wait", sized by the same CSS rule
 * as the img) holds its place, so nothing moves when it arrives.
 *
 * `loadWhenSettled` (the damage map's sideways photo strip): also ask for
 * the file once the page has settled (afterPageSettles), near or not. The
 * screen-edge margin doesn't reach into a sideways-scrolling row, so tiles
 * swiped into view would otherwise each show the empty box for a moment on
 * a slow link; this way they are ready, as before, but only after the
 * page's own files (scripts, the 3D model) have had the link to themselves:
 * about 40 thumbnails at about 6 KB slowed the model by 0.6-0.8 s on Slow 4G
 * when they loaded alongside it (measured).
 *
 * `notBeforeSettled` (the Cases list): don't ask for the file before the
 * page has settled (afterPageSettles), however near it is; then as usual,
 * once it is near. On staging the list's first page had 29 thumbnails
 * (about 20 KB each) that took all 6 connections from 2.7 s to 8.9 s on
 * Slow 4G, and a small script React needed waited behind them: the list
 * answered a click at 9.1 s instead of about 4.5 s (Dec 2026). Every
 * thumbnail also asks at low priority (fetchPriority), behind the page's
 * own files. */
export function LazyThumb({
  src,
  alt,
  loadWhenSettled = false,
  notBeforeSettled = false,
}: {
  src: string;
  alt: string;
  loadWhenSettled?: boolean;
  notBeforeSettled?: boolean;
}) {
  const ref = useRef<HTMLSpanElement>(null);
  const [near, setNear] = useState(false);
  const [settled, setSettled] = useState(!notBeforeSettled);
  useEffect(() => {
    if (settled) return;
    return afterPageSettles(() => setSettled(true));
  }, [settled]);
  useEffect(() => {
    const el = ref.current;
    if (near || !settled || !el) return;
    if (typeof IntersectionObserver === "undefined") {
      const t = setTimeout(() => setNear(true), 0);
      return () => clearTimeout(t);
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) setNear(true);
      },
      { rootMargin: NEAR, scrollMargin: NEAR },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [near, settled]);
  useEffect(() => {
    if (near || !loadWhenSettled) return;
    return afterPageSettles(() => setNear(true));
  }, [near, loadWhenSettled]);
  if (near) {
    // eslint-disable-next-line @next/next/no-img-element
    return <img src={src} alt={alt} decoding="async" fetchPriority="low" />;
  }
  return <span ref={ref} className="lazy-thumb-wait" aria-hidden="true" />;
}
