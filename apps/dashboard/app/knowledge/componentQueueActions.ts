"use server";

import { revalidatePath } from "next/cache";
import { unstable_rethrow } from "next/navigation";
import { decideComponentQueue, getComponentQueue } from "@/lib/api";
import { seg } from "@/lib/apiPath";
import type { ComponentQueue, QueueAction } from "@/lib/componentQueue";

/** Step 3C, admins only (the API refuses anyone else): the queue of new
 * components and the library's versions. Errors are returned for the tab
 * to show inline. */
export async function getComponentQueueAction(): Promise<ComponentQueue | { error: string }> {
  try {
    return await getComponentQueue();
  } catch (err) {
    unstable_rethrow(err);
    return { error: err instanceof Error ? err.message : "Couldn't load the queue" };
  }
}

async function decide(path: string, init: { method?: "POST" | "DELETE"; body?: unknown } = {}): Promise<ComponentQueue | { error: string }> {
  try {
    const out = await decideComponentQueue(path, init);
    revalidatePath("/knowledge");
    return out;
  } catch (err) {
    unstable_rethrow(err);
    return { error: err instanceof Error ? err.message : "The decision wasn't saved" };
  }
}

const ACTIONS: readonly QueueAction[] = ["approve", "merge", "edit", "reject", "retire"];

/** approve / merge {into} / edit {fields} / reject / retire. */
export async function decideComponentAction(key: string, action: QueueAction, body?: Record<string, unknown>) {
  if (!ACTIONS.includes(action)) return { error: "Not a decision." };
  return decide(`/${seg(key)}/${action}`, { body: body ?? {} });
}

export async function addComponentAliasAction(targetKey: string, text: string, kind: "synonym" | "typo" = "synonym") {
  return decide("/aliases", { body: { target_key: targetKey, text, kind } });
}

export async function removeComponentAliasAction(aliasId: number) {
  return decide(`/aliases/${seg(aliasId)}`, { method: "DELETE" });
}

/** expectedLatest: the latest version the page showed -- refused (409
 * stale_page) when the library moved since (review-3c L6). */
export async function rollbackLibraryAction(version: number, expectedLatest: number) {
  return decide("/rollback", { body: { version, expected_latest: expectedLatest } });
}

/** Review-3c-collateral-2: "Clear selected" on a removal's copies list --
 * the ticked ones cleared for good, the rest kept, the list closed. */
export async function clearCopiesAction(version: number, ids: number[]) {
  return decide("/copies/clear", { body: { version, ids } });
}

/** Review-3c-privacy M1: one other name removed for privacy, for good. */
export async function redactAliasAction(aliasId: number) {
  return decide(`/aliases/${seg(aliasId)}/redact`, { body: {} });
}

/** Review-3c M5: remove for privacy -- every text it had, for good. */
/** texts: the part's texts ticked as personal data (at least one). */
export async function redactComponentAction(key: string, texts: string[]) {
  return decide(`/${seg(key)}/redact`, { body: { texts } });
}
