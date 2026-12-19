import { App, Modal, Notice, TFile, getAllTags } from "obsidian";
import { taskState, valuesOf } from "./organizer";

/**
 * Deletes archived tasks that match a rule, once they've been archived for a
 * while — TaskNotes' own auto-archive, one step further. Matching tasks are
 * deleted exactly the way TaskNotes' "Delete task" does it (its own
 * taskService.deleteTask: calendar event removed, file moved to the trash
 * per Obsidian's "Deleted files" setting), so nothing is erased outright.
 *
 * Rules are coordinates over a list of properties, like the pivot view's:
 * with properties "priority, action, item", the rule "Administration, Errands, *"
 * matches a task whose priority is Administration and action is Errands, whatever its
 * item. "*" matches anything, even no value; a rule shorter than the list
 * leaves the rest as "*".
 *
 * TaskNotes doesn't record when a task was archived, so the time is kept on
 * the note itself, in a "dateArchived" property written the first time a
 * matching archived task is seen (and removed if it's unarchived). A task
 * archived while no device was watching is counted from when one first sees
 * it — never earlier, so nothing is deleted sooner than the interval says.
 *
 * A task can be kept out of every rule: "retain: true" in its properties, or a
 * #keep tag. A kept task is never deleted, and has no clock running — taking
 * the mark off starts the waiting period fresh.
 */

/** The property that exempts a task from every deletion rule, and the tag that does the same. */
export const RETAIN_FIELD = "retain";
const KEEP_TAG = "keep";

/** Whether a note is marked to be kept: retain true/yes/1 in its properties, or a #keep tag. */
export function isRetained(app: App, file: TFile): boolean {
	const cache = app.metadataCache.getFileCache(file);
	if (!cache) return false;
	const raw = cache.frontmatter?.[RETAIN_FIELD];
	if (raw === true || (typeof raw === "string" && ["true", "yes", "1"].includes(raw.trim().toLowerCase())) || raw === 1) {
		return true;
	}
	return (getAllTags(cache) ?? []).some((tag) => tag.replace(/^#/, "").toLowerCase() === KEEP_TAG);
}

/** Flips "retain" on a note: sets it to true, or removes it. Returns whether the note is now kept. */
export async function toggleRetain(app: App, file: TFile): Promise<boolean> {
	let kept = false;
	await app.fileManager.processFrontMatter(file, (fm: Record<string, unknown>) => {
		const was = fm[RETAIN_FIELD] === true || String(fm[RETAIN_FIELD]).toLowerCase() === "true";
		if (was) delete fm[RETAIN_FIELD];
		else fm[RETAIN_FIELD] = true;
		kept = !was;
	});
	return kept;
}

export interface DeleteSettings {
	// Properties the rules' coordinates refer to, in order.
	levels: string[];
	// One rule per line: comma-separated values, "*" for any.
	rules: string[];
	// How long a matching task stays archived before it's deleted.
	afterDays: number;
}

export const DEFAULT_DELETE_SETTINGS: DeleteSettings = {
	levels: ["priority", "action", "item"],
	rules: ["Administration, Errands, *"],
	afterDays: 7,
};

/** The frontmatter property recording when a task was archived. */
export const ARCHIVED_AT_FIELD = "dateArchived";

const DAY_MS = 24 * 60 * 60 * 1000;

function parseRule(line: string): string[] {
	return line.split(",").map((part) => part.trim());
}

/** Whether a task with this frontmatter matches any rule. */
function matchesRules(settings: DeleteSettings, frontmatter: Record<string, unknown>): boolean {
	return settings.rules
		.filter((line) => line.trim())
		.some((line) =>
			parseRule(line).every((wanted, i) => {
				const property = settings.levels[i];
				if (wanted === "*" || wanted === "" || property === undefined) return true;
				return valuesOf(frontmatter[property]).some((value) => value.toLowerCase() === wanted.toLowerCase());
			})
		);
}

/** A date as TaskNotes writes them: local ISO time with its offset ("2026-10-18T12:22:05.818-04:00"). */
function localIso(date: Date): string {
	const pad = (n: number, width = 2) => String(Math.abs(n)).padStart(width, "0");
	const offset = -date.getTimezoneOffset();
	return (
		`${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
		`T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}.${pad(date.getMilliseconds(), 3)}` +
		`${offset >= 0 ? "+" : "-"}${pad(Math.floor(Math.abs(offset) / 60))}:${pad(Math.abs(offset) % 60)}`
	);
}

export interface CleanupPlan {
	// Archived and matching, interval passed: ready to delete. ("Ready", not
	// "due", which is TaskNotes' own due-date property.)
	ready: { file: TFile; archivedAt: Date }[];
	// Archived and matching, interval still running.
	waiting: { file: TFile; archivedAt: Date; deleteAt: Date }[];
	// Archived and matching, but not stamped yet: the clock starts when they are.
	unstamped: TFile[];
	// Unarchived but still stamped, or kept: the stamp comes off.
	stale: TFile[];
	// Archived and matching a rule, but marked to be kept.
	kept: TFile[];
}

export function planCleanup(app: App, settings: DeleteSettings, now = new Date()): CleanupPlan {
	const plan: CleanupPlan = { ready: [], waiting: [], unstamped: [], stale: [], kept: [] };
	const interval = Math.max(0, settings.afterDays) * DAY_MS;
	for (const file of app.vault.getMarkdownFiles()) {
		const state = taskState(app, file);
		if (!state) continue;
		const frontmatter = (app.metadataCache.getFileCache(file)?.frontmatter ?? {}) as Record<string, unknown>;
		const stamp = frontmatter[ARCHIVED_AT_FIELD];
		if (!state.archived) {
			if (stamp !== undefined) plan.stale.push(file);
			continue;
		}
		if (!matchesRules(settings, frontmatter)) continue;
		if (isRetained(app, file)) {
			plan.kept.push(file);
			if (stamp !== undefined) plan.stale.push(file);
			continue;
		}
		const archivedAt = typeof stamp === "string" ? new Date(stamp) : null;
		if (!archivedAt || Number.isNaN(archivedAt.getTime())) {
			plan.unstamped.push(file);
			continue;
		}
		const deleteAt = new Date(archivedAt.getTime() + interval);
		if (deleteAt <= now) plan.ready.push({ file, archivedAt });
		else plan.waiting.push({ file, archivedAt, deleteAt });
	}
	plan.waiting.sort((a, b) => a.deleteAt.getTime() - b.deleteAt.getTime());
	return plan;
}

/** Starts the clock on unstamped matches, and takes the stamp off tasks that were unarchived. */
export async function stampArchived(app: App, plan: CleanupPlan, now = new Date()): Promise<void> {
	const stamp = localIso(now);
	for (const file of plan.unstamped) {
		await app.fileManager.processFrontMatter(file, (fm: Record<string, unknown>) => {
			if (fm[ARCHIVED_AT_FIELD] === undefined) fm[ARCHIVED_AT_FIELD] = stamp;
		});
	}
	for (const file of plan.stale) {
		await app.fileManager.processFrontMatter(file, (fm: Record<string, unknown>) => {
			delete fm[ARCHIVED_AT_FIELD];
		});
	}
}

type TaskNotesDeleteLike = {
	cacheManager?: { getTaskInfo?(path: string): unknown };
	taskService?: { deleteTask?(task: unknown): Promise<void> };
};

/**
 * Deletes each task ready to delete the way TaskNotes' own "Delete task" does; Obsidian's
 * move-to-trash if TaskNotes' service isn't reachable. Re-checks each one
 * first, in case it was unarchived since the plan was made.
 */
export async function deleteReady(app: App, settings: DeleteSettings, plan: CleanupPlan): Promise<number> {
	const tasknotes = (app as unknown as { plugins?: { plugins?: Record<string, TaskNotesDeleteLike> } }).plugins?.plugins
		?.tasknotes;
	let deleted = 0;
	for (const { file } of plan.ready) {
		if (!app.vault.getAbstractFileByPath(file.path)) continue;
		const state = taskState(app, file);
		const frontmatter = (app.metadataCache.getFileCache(file)?.frontmatter ?? {}) as Record<string, unknown>;
		if (!state?.archived || !matchesRules(settings, frontmatter) || isRetained(app, file)) continue;
		try {
			const task = await tasknotes?.cacheManager?.getTaskInfo?.(file.path);
			if (task && tasknotes?.taskService?.deleteTask) await tasknotes.taskService.deleteTask(task);
			else await app.fileManager.trashFile(file);
			deleted += 1;
		} catch (error) {
			console.error(`[tasknotes-enhanced] Couldn't delete archived task ${file.path}`, error);
		}
	}
	return deleted;
}

/** What would be deleted now and later, with a button to delete what's ready. */
export class CleanupPreviewModal extends Modal {
	constructor(
		app: App,
		private plan: CleanupPlan,
		private settings: DeleteSettings,
		private onDelete: () => void
	) {
		super(app);
	}

	onOpen(): void {
		const { contentEl, plan } = this;
		const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;
		const date = (d: Date) => d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
		this.setTitle("Archived-task deletion");
		contentEl.createEl("p", {
			text: `Archived tasks matching ${this.settings.rules.filter((r) => r.trim()).map((r) => `(${r})`).join(", ") || "no rule"} over ${this.settings.levels.join(", ")} are deleted ${plural(this.settings.afterDays, "day")} after archiving.`,
		});
		const section = (title: string, rows: [string, string][]) => {
			if (rows.length === 0) return;
			contentEl.createEl("p", { text: title });
			const list = contentEl.createDiv({ cls: "pivot-organize__list" });
			for (const [name, detail] of rows) {
				const row = list.createDiv({ cls: "pivot-organize__row" });
				row.createSpan({ cls: "pivot-organize__name", text: name });
				row.createSpan({ cls: "pivot-organize__path", text: detail });
			}
		};
		section(
			`Ready to delete (${plan.ready.length}):`,
			plan.ready.map(({ file, archivedAt }) => [file.basename, `archived ${date(archivedAt)}`])
		);
		section(
			`Still within the waiting period (${plan.waiting.length}):`,
			plan.waiting.map(({ file, deleteAt }) => [file.basename, `deleted after ${date(deleteAt)}`])
		);
		section(
			`Waiting period not started yet (${plan.unstamped.length}) — it starts the next time a device with deletion on checks:`,
			plan.unstamped.map((file) => [file.basename, "archived; no dateArchived yet"])
		);
		section(
			`Kept — marked retain, never deleted (${plan.kept.length}):`,
			plan.kept.map((file) => [file.basename, "retain: true or #keep"])
		);
		if (plan.ready.length + plan.waiting.length + plan.unstamped.length + plan.kept.length === 0) {
			contentEl.createEl("p", { text: "No archived task matches the rules." });
		}
		const buttons = contentEl.createDiv({ cls: "modal-button-container" });
		if (plan.ready.length > 0) {
			buttons
				.createEl("button", { cls: "mod-warning", text: `Delete ${plural(plan.ready.length, "task")} now` })
				.addEventListener("click", () => {
					this.close();
					this.onDelete();
				});
		}
		buttons.createEl("button", { text: "Close" }).addEventListener("click", () => this.close());
	}

	onClose(): void {
		this.contentEl.empty();
	}
}

/** Runs one pass: stamps, then deletes what's ready, with a notice when anything goes. Returns how many were deleted. */
export async function runCleanup(app: App, settings: DeleteSettings): Promise<number> {
	const plan = planCleanup(app, settings);
	await stampArchived(app, plan);
	const deleted = await deleteReady(app, settings, plan);
	if (deleted > 0) new Notice(`Deleted ${deleted} archived task${deleted === 1 ? "" : "s"} (moved to the trash).`);
	return deleted;
}
