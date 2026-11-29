/** "You have unsaved changes. Leave this page anyway?" for a page holding
 * work that would be lost: the New case wizard (components/intake/
 * IntakeWizard.tsx) and the case page (lib/caseState.ts). The browser's own
 * prompt covers closing the tab and reloading (beforeunload); in-app links
 * (the sidebar, breadcrumbs, "Back to cases") never fire beforeunload, so
 * their clicks are caught too, in the capture phase, before Next's <Link>
 * starts the page change. Moved here from IntakeWizard.tsx on 2026-11-26 so
 * the case page asks the same way. */
import { useEffect } from "react";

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

/** While `active`, leaving asks first with `message` (an in-app link) or
 * the browser's own words (reload, close, another site). `staysOnPage`
 * must be a stable function (module level), or the guard is set up again
 * on every render. */
export function useLeaveGuard(active: boolean, message: string, staysOnPage?: (url: URL) => boolean): void {
  useEffect(() => {
    if (!active) return;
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
