"use client";

import { useEffect, useRef, useState } from "react";

// How near the screen (or the visible part of a scrolling strip) a thumbnail
// must be before its file is asked for.
const NEAR = "200px";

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
 * as the img) holds its place, so nothing moves when it arrives. */
export function LazyThumb({ src, alt }: { src: string; alt: string }) {
  const ref = useRef<HTMLSpanElement>(null);
  const [near, setNear] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (near || !el) return;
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
  }, [near]);
  if (near) {
    // eslint-disable-next-line @next/next/no-img-element
    return <img src={src} alt={alt} decoding="async" />;
  }
  return <span ref={ref} className="lazy-thumb-wait" aria-hidden="true" />;
}
