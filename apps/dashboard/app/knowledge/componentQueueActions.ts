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

export async function rollbackLibraryAction(version: number) {
  return decide("/rollback", { body: { version } });
}
