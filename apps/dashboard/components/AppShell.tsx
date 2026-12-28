"use client";

import { useEffect, useRef, useState } from "react";
import { usePathname } from "next/navigation";
import { Menu } from "lucide-react";
import { Sidebar } from "@/components/Sidebar";
import { ThemeToggle } from "@/components/ThemeToggle";
import { UserMenu } from "@/components/UserMenu";
import { SessionGuard } from "@/components/SessionGuard";
import { CurrentUserProvider } from "@/components/CurrentUser";
import type { CurrentUser } from "@/lib/api";
import { isPublicPage } from "@/lib/publicPages";
import { SIDE_MENU_DRAWER_QUERY, SIDE_MENU_ID } from "@/lib/sideMenu";
// The app's own error, global-error and loading screens, in the same first
// scripts as this shell (every page's). Each is a separate entry to the
// bundler, so each had a small file of its own: three more requests with
// every first page, and the error screen's file asked for only after those
// scripts had run, so React waited for it before the page answered a click.
// On Slow 4G over HTTP/1.1 (6 connections) that late file sat behind the
// Cases list's photos from 4.0 s to 8.9 s (staging, Dec 2026). Imported
// here, their code is already loaded and none of them needs a file of its
// own (scripts/check-speed-batch-2b.mjs checks the build).
import "@/app/error";
import "@/app/global-error";
import "@/app/loading";

/** Whether Esc and the focus return belong to the side menu: focus is in
 * it, or nowhere in particular (the page body, e.g. after a tap on the
 * backdrop). Not when it's in a dialog opened over the menu, such as
 * SessionGuard's sign-in box. */
function focusIsInMenu(): boolean {
  const active = document.activeElement;
  return !active || active === document.body || Boolean(document.getElementById(SIDE_MENU_ID)?.contains(active));
}

/** Another modal dialog is up (a case record, the part picker, sign-in...;
 * every dialog here sets aria-modal): the menu would open underneath it. */
function anotherDialogIsOpen(): boolean {
  return document.querySelector(`[aria-modal="true"]:not(#${SIDE_MENU_ID})`) !== null;
}

/** Sidebar + top bar around every page except the public ones (sign-in,
 * request access, invite links, privacy notice; lib/publicPages.ts), which
 * are drawn on their own. A client component because it depends on the
 * current path. */
export function AppShell({ user, children }: { user: CurrentUser | null; children: React.ReactNode }) {
  const pathname = usePathname();
  const bare = isPublicPage(pathname);
  const mustChangePassword = Boolean(user?.must_change_password);

  // The side menu as a drawer, on narrow screens only (lib/sideMenu.ts):
  // the top bar's menu button opens it; a link, the backdrop or Esc closes
  // it. Wider screens never show the button, so this stays false there.
  const [menuOpen, setMenuOpen] = useState(false);
  const menuButtonRef = useRef<HTMLButtonElement | null>(null);
  const menuWasOpen = useRef(false);
  // Any page change closes it too (a link in it, or the browser's Back).
  const [menuPath, setMenuPath] = useState(pathname);
  if (menuPath !== pathname) {
    setMenuPath(pathname);
    setMenuOpen(false);
  }

  // A temporary password has to be replaced before anything else; the API
  // refuses everything else meanwhile (app/auth/middleware.py). /account is
  // now only that forced change (everyone else is sent on to /settings).
  // The root layout already redirects every other page on the server, and
  // the shell offers no links away from /account (Sidebar, UserMenu), so
  // this is only a fallback. It's a full page load, never router.replace():
  // a client navigation racing the server's own redirect crashes Next's
  // router (React error #310) and strands the browser on the wrong page.
  useEffect(() => {
    if (!bare && mustChangePassword && pathname !== "/account") window.location.replace("/account");
  }, [bare, mustChangePassword, pathname]);

  // While the drawer is open: Esc closes it, the page behind it doesn't
  // scroll, and widening the window past the breakpoint (turning a tablet)
  // closes it, since the side menu is then back in its place.
  useEffect(() => {
    if (!menuOpen) return;
    const narrow = window.matchMedia(SIDE_MENU_DRAWER_QUERY);
    // Only an Esc meant for the menu: not one a dialog over it has handled
    // or that was pressed in that dialog.
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented && focusIsInMenu()) setMenuOpen(false);
    };
    const onResize = () => {
      if (!narrow.matches) setMenuOpen(false);
    };
    // Already wider than the breakpoint (resized between the tap and now):
    // no change event would come, so close it here.
    if (!narrow.matches) {
      onResize();
      return;
    }
    document.addEventListener("keydown", onKey);
    narrow.addEventListener("change", onResize);
    document.body.classList.add("side-menu-open");
    return () => {
      document.removeEventListener("keydown", onKey);
      narrow.removeEventListener("change", onResize);
      document.body.classList.remove("side-menu-open");
    };
  }, [menuOpen]);

  // Focus goes back to the menu button when the drawer closes (the drawer
  // moves it in when it opens: components/Sidebar.tsx), unless it has
  // moved on to a dialog opened over the menu meanwhile.
  useEffect(() => {
    if (menuWasOpen.current && !menuOpen && focusIsInMenu()) menuButtonRef.current?.focus();
    menuWasOpen.current = menuOpen;
  }, [menuOpen]);

  if (bare) return <>{children}</>;

  const closeMenu = () => setMenuOpen(false);
  const openMenu = () => {
    if (!anotherDialogIsOpen()) setMenuOpen(true);
  };

  return (
    <CurrentUserProvider value={user}>
      <div className="app-shell">
        <Sidebar locked={mustChangePassword} open={menuOpen} onClose={closeMenu} />
        {menuOpen && <div className="side-menu-backdrop" onClick={closeMenu} aria-hidden="true" />}

        {/* inert while the drawer is open: the page behind it can't be
            clicked or tabbed into, so focus stays in the drawer. */}
        <div className="main-column" inert={menuOpen}>
          <header className="top-bar">
            <button
              ref={menuButtonRef}
              type="button"
              className="side-menu-button"
              aria-label="Open menu"
              aria-controls={SIDE_MENU_ID}
              aria-expanded={menuOpen}
              onClick={openMenu}
            >
              <Menu aria-hidden="true" style={{ width: 20, height: 20 }} />
            </button>

            <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
              <span className="top-bar-tagline" style={{ fontSize: "11px", fontWeight: 700, letterSpacing: "0.06em", color: "var(--text-muted)", textTransform: "uppercase" }}>
                Autonomous Claims & Loss Adjusting Workstation
              </span>
            </div>

            <div style={{ marginLeft: "auto", display: "flex", gap: 12, alignItems: "center" }}>
              <ThemeToggle />
              {user && <UserMenu user={user} />}
            </div>
          </header>

          <main className="main-content">{children}</main>
        </div>
      </div>
      {user && <SessionGuard user={user} />}
    </CurrentUserProvider>
  );
}
