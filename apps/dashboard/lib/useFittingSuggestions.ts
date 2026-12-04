"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { getFittingSuggestionsAction } from "@/app/reports/actions";
import type { FittingPartAsked, FittingSuggestion } from "@/lib/api";

export type PartOffers = { lines: FittingSuggestion[]; scope: string | null };

export type FittingOffers = {
  /** Per damage item, in order: its offers, or null while not loaded yet. */
  byIndex: (PartOffers | null)[];
  /** Whether past cases were asked (staff and price-book readers). */
  past: boolean;
  /** Why the last ask failed (a 429, a lost connection); null otherwise. */
  error: string | null;
  /** Ask again for the parts not loaded yet (review-4a L6). */
  retry: () => void;
};

const MAX_ASKED = 60;
const keyOf = (a: FittingPartAsked) => JSON.stringify([a.part, a.other_part_name ?? null, Boolean(a.unsided)]);

/** "Fittings to renew" (step 4A): the lines offered under each listed part,
 * asked once per part (POST /reports/{id}/fittings/suggestions) -- a part
 * added later is asked about on its own, a moment after the list settles.
 * Kept per part, so a row removed above another never shows the other's
 * offers. Off (enabled false): nothing is asked. */
export function useFittingSuggestions(reportId: string, asked: FittingPartAsked[], enabled: boolean): FittingOffers {
  const [found, setFound] = useState<Map<string, PartOffers>>(() => new Map());
  const [past, setPast] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const known = useRef<Set<string>>(new Set());
  const mounted = useRef(true);
  const askedKey = useMemo(() => JSON.stringify(asked.map(keyOf)), [asked]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    if (!enabled) return;
    const timer = window.setTimeout(() => {
      const wanted: FittingPartAsked[] = [];
      for (const a of asked) {
        const key = keyOf(a);
        if (!a.part || known.current.has(key) || wanted.length >= MAX_ASKED) continue;
        known.current.add(key);
        wanted.push(a);
      }
      if (!wanted.length) return;
      void getFittingSuggestionsAction(reportId, wanted).then((res) => {
        if (!mounted.current) return;
        if ("error" in res) {
          // Asked again on the next change of the list.
          wanted.forEach((a) => known.current.delete(keyOf(a)));
          setError(res.error);
          return;
        }
        setError(null);
        setPast(res.past);
        setFound((cur) => {
          const next = new Map(cur);
          wanted.forEach((a, i) => next.set(keyOf(a), res.parts[i] ?? { lines: [], scope: null }));
          return next;
        });
      });
    }, 400);
    return () => window.clearTimeout(timer);
    // askedKey stands for `asked`: a new array of the same parts asks nothing.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reportId, askedKey, enabled, attempt]);

  const retry = useCallback(() => {
    setError(null);
    setAttempt((n) => n + 1);
  }, []);

  const byIndex = useMemo(
    () => asked.map((a) => (!a.part ? { lines: [], scope: null } : found.get(keyOf(a)) ?? null)),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [askedKey, found]
  );
  return { byIndex, past, error, retry };
}
