/** "You have unsaved changes. Leave this page anyway?" for a page holding
 * work that would be lost: the New case wizard (components/intake/
 * IntakeWizard.tsx) and the case page (lib/caseState.ts). The browser's own
 * prompt covers closing the tab and reloading (beforeunload); in-app links
 * (the sidebar, breadcrumbs, "Back to cases") never fire beforeunload, so
 * their clicks are caught too, in the capture phase, before Next's <Link>
 * starts the page change. Moved here from IntakeWizard.tsx on 2026-11-26 so
 * the case page asks the same way.
 *
 * With `browserBack` (the case page; second review, 29 Nov 2026) the
 * browser's Back / Forward asks too: Next changes page on the client, with
 * no unload and no click. While there is unsaved work one history entry of
 * our own sits above the page's; Back from it lands on the page's own
 * entry -- still this page -- and asks. Stay: our entry goes back on top.
 * Leave: on to where Back was going. Once everything is saved our entry is
 * taken off again, so Back works in one press. Nothing is stored anywhere. */
import { useEffect, useRef } from "react";

/** The guards on now (one per page holding unsaved work), so signing out
 * can ask first (review L7): it ends the session, and the browser's own
 * "Leave site?" came only after that. */
const activeGuards = new Set<symbol>();
/** Set once the person agreed to leave (signing out anyway): the
 * browser's prompt doesn't ask a second time. */
let leavingOnPurpose = false;

/** Whether a page holds unsaved work that leaving would lose. */
export function hasUnsavedWork(): boolean {
  return activeGuards.size > 0;
}

/** The person chose to leave anyway: no second prompt on the way out. */
export function leaveOnPurpose(): void {
  leavingOnPurpose = true;
}

/** Our history entry: the page's own URL, Next's state copied in (its
 * patched pushState does that), and our mark. */
const UNSAVED_ENTRY = "__carlinkUnsaved";

function pushUnsavedEntry(): void {
  const state = window.history.state && typeof window.history.state === "object" ? window.history.state : {};
  window.history.pushState({ ...state, [UNSAVED_ENTRY]: true }, "", window.location.href);
}

/** Whether this browser tab has an earlier page to go back to, where the
 * browser can say (the Navigation API's canGoBack); null where it can't. */
export function canGoBack(): boolean | null {
  const nav = (window as Window & { navigation?: { canGoBack?: unknown } }).navigation;
  return nav && typeof nav.canGoBack === "boolean" ? nav.canGoBack : null;
}

/** How long after "Leave" a page still showing means Back had nowhere to
 * go (a browser without canGoBack): the guards are armed again. */
export const REARM_AFTER_MS = 500;

/** Back / Forward asks while `active` (see the module note). Our own entry
 * is tracked here, not by its mark: Next replaces the current entry's state
 * on every refresh. */
function useBrowserBackGuard(active: boolean, message: string): void {
  const messageRef = useRef(message);
  const activeRef = useRef(active);
  useEffect(() => {
    messageRef.current = message;
    activeRef.current = active;
  });
  const mounted = useRef(false);
  // Our entry is in the history, right above the page's own.
  const pushed = useRef(false);
  // A popstate we caused ourselves (taking our entry off): not the person's.
  const ownPop = useRef(false);

  useEffect(() => {
    if (active && !pushed.current) {
      pushUnsavedEntry();
      pushed.current = true;
    } else if (!active && pushed.current) {
      // Everything saved (or discarded) while the page is still here: our
      // entry is the current one -- this page changes no history itself --
      // and comes off, so the next Back leaves in one press.
      pushed.current = false;
      ownPop.current = true;
      window.history.back();
    }
  }, [active]);

  useEffect(() => {
    mounted.current = true;
    const onPop = (e: PopStateEvent) => {
      if (ownPop.current) {
        ownPop.current = false;
        return;
      }
      // Not ours to ask about: no unsaved work, or a #fragment (no state).
      if (!pushed.current || e.state === null) return;
      // Back from our entry: still on this page, one entry down.
      if (!window.confirm(messageRef.current)) {
        pushUnsavedEntry();
        return;
      }
      // Nothing behind this page (opened in a new tab): there is nowhere to
      // go, so nothing is switched off -- the guards stay armed for the
      // unsaved work still on the page (third review L1).
      if (canGoBack() === false) {
        pushUnsavedEntry();
        return;
      }
      pushed.current = false;
      leaveOnPurpose();
      const here = window.location.href;
      window.history.back();
      // A browser that can't say: still here, at the same address, a moment
      // later means Back went nowhere -- arm the guards again.
      window.setTimeout(() => {
        if (!mounted.current || !activeRef.current || pushed.current || window.location.href !== here) return;
        leavingOnPurpose = false;
        pushUnsavedEntry();
        pushed.current = true;
      }, REARM_AFTER_MS);
    };
    window.addEventListener("popstate", onPop);
    return () => {
      mounted.current = false;
      window.removeEventListener("popstate", onPop);
    };
  }, []);
}

/** The link a click would follow away from this page, or null when the
 * click doesn't leave it: not a plain left click (a new tab or window loses
 * nothing), a new-tab link, a download, a #hash, another site (its own
 * beforeunload asks), or an address `staysOnPage` says keeps this page. */
export function leavingLink(e: MouseEvent, staysOnPage?: (url: URL) => boolean): HTMLAnchorElement | null {
  if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return null;
  const link = (e.target as HTMLElement | null)?.closest?.("a[href]") as HTMLAnchorElement | null;
  if (!link || link.target === "_blank" || link.hasAttribute("download") || link.getAttribute("href")?.startsWith("#")) return null;
  const url = new URL(link.href, window.location.href);
  if (url.origin !== window.location.origin) return null;
  if (staysOnPage?.(url)) return null;
  return link;
}

/** The same page at another ?query: the case page's own "?tab=annexA"
 * links switch the tab in place and keep every draft. */
export function samePath(url: URL): boolean {
  return url.pathname === window.location.pathname;
}

/** While `active`, leaving asks first with `message` (an in-app link, and
 * with `browserBack` the browser's Back / Forward) or the browser's own
 * words (reload, close, another site). `staysOnPage` must be a stable
 * function (module level), or the guard is set up again on every render. */
export function useLeaveGuard(
  active: boolean,
  message: string,
  staysOnPage?: (url: URL) => boolean,
  opts: { browserBack?: boolean } = {}
): void {
  useBrowserBackGuard(active && Boolean(opts.browserBack), message);
  useEffect(() => {
    if (!active) return;
    // A new page's work: a "leave anyway" said on an earlier one is spent.
    leavingOnPurpose = false;
    const token = Symbol("leave-guard");
    activeGuards.add(token);
    const beforeUnload = (e: BeforeUnloadEvent) => {
      if (leavingOnPurpose) return;
      e.preventDefault();
      e.returnValue = "";
    };
    const linkClick = (e: MouseEvent) => {
      if (!leavingLink(e, staysOnPage)) return;
      if (!window.confirm(message)) {
        e.preventDefault();
        e.stopPropagation();
      }
    };
    window.addEventListener("beforeunload", beforeUnload);
    document.addEventListener("click", linkClick, true);
    return () => {
      activeGuards.delete(token);
      window.removeEventListener("beforeunload", beforeUnload);
      document.removeEventListener("click", linkClick, true);
    };
  }, [active, message, staysOnPage]);
}
