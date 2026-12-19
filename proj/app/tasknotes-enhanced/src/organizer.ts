import { App, Modal, Notice, TFile, TFolder, getAllTags, normalizePath } from "obsidian";
import { parseEnumerations } from "./patchKanbanPivot";
import type { EnumerationSpec } from "./types";

/**
 * Files task notes into folders by their own properties — e.g.
 * TaskNotes/Tasks/{domain}/{focus}, with an extra {person} level when focus is
 * People — and keeps them there as those properties change.
 *
 * Independent of TaskNotes' internals: it reads frontmatter and moves notes
 * through Obsidian's own API (renameFile, which rewrites links to a moved
 * note when "Automatically update internal links" is on). TaskNotes finds
 * tasks by tag, not folder, so a moved task stays a task.
 *
 * Configured in the plugin's settings (see FolderSettings): a root folder,
 * the levels — properties, outermost first, each level a folder named by the
 * note's value — and exceptions that use other levels for notes with given
 * values. Only task notes already under the root are touched. A note missing
 * a value stops at the level above it: a People task with no person sits in
 * .../People/. Archived tasks stay where they are.
 *
 * With an enumerations file (the pivot view's, see types.ts), every declared
 * combination of values gets its folder ahead of time, so the tree is there
 * to browse and file into before any task needs it.
 *
 * Card layout (on by default): below the last of the levels, a task goes into
 * a subfolder worked out from what kind of card it is and what it belongs to
 * — see cardSubfolder. This is the same set of rules as TaskNotes/Views/refile.py.
 */

export interface FolderSettings {
	root: string;
	// Properties, outermost first.
	levels: string[];
	// One exception per line: "focus=People: domain, focus, person". Several
	// conditions join with "&"; "|" accepts any of several values.
	exceptions: string[];
	// Vault path of an enumerations JSON file; "" for none.
	enumerationsPath: string;
	createFromEnumerations: boolean;
	// File each card by its kind and what it belongs to, below the levels.
	cardLayout: boolean;
}

export const DEFAULT_FOLDER_SETTINGS: FolderSettings = {
	root: "TaskNotes/Tasks",
	levels: ["domain", "focus"],
	exceptions: ["focus=People: domain, focus, person"],
	enumerationsPath: "TaskNotes/Views/enumerations.json",
	createFromEnumerations: true,
	cardLayout: true,
};

interface FolderRule {
	when: Record<string, string[]>;
	folders: string[];
}

interface FolderRules {
	root: string;
	// Exceptions first, in order; the plain levels last, matching everything.
	rules: FolderRule[];
	enumerations: EnumerationSpec | null;
	// TaskNotes' archive folder when its "Move archived tasks" is on: archived
	// tasks are filed under it by the same levels, so the archive mirrors the
	// task tree. Null when TaskNotes leaves archived tasks where they are.
	archiveRoot: string | null;
	cardLayout: boolean;
}

export interface PlannedMove {
	file: TFile;
	from: string;
	to: string;
	// Card layout: the levels' folder the note was filed under. Folders below
	// it that the move empties are removed; it and its parents stay.
	base?: string;
}

export interface FolderPlan {
	root: string;
	moves: PlannedMove[];
	skipped: { file: TFile; reason: string }[];
	// Folders the enumerations call for that don't exist yet.
	createFolders: string[];
	// Whether emptied folders are kept (they're part of the declared tree).
	keepEmpty: boolean;
}

const listOf = (text: string) =>
	text
		.split(",")
		.map((part) => part.trim())
		.filter((part) => part.length > 0);

/** One exception line, or null (with why) if it doesn't parse. */
export function parseException(line: string): FolderRule | string {
	const colon = line.indexOf(":");
	if (colon === -1) return `missing ":" — expected "property=value: level, level"`;
	const when: Record<string, string[]> = {};
	for (const condition of line.slice(0, colon).split("&")) {
		const equals = condition.indexOf("=");
		const property = condition.slice(0, equals).trim();
		const values = condition
			.slice(equals + 1)
			.split("|")
			.map((value) => value.trim())
			.filter((value) => value.length > 0);
		if (equals === -1 || !property || values.length === 0) return `"${condition.trim()}" isn't property=value`;
		when[property] = values;
	}
	const folders = listOf(line.slice(colon + 1));
	if (folders.length === 0) return "no levels after the colon";
	return { when, folders };
}

/** Builds the rules from settings, loading the enumerations file if one is set; null (with a notice) if unusable. */
export async function loadFolderRules(app: App, settings: FolderSettings, quiet = false): Promise<FolderRules | null> {
	const fail = (message: string) => {
		if (!quiet) new Notice(`Task folders: ${message}`);
		return null;
	};
	const root = normalizePath(settings.root.trim());
	if (!settings.root.trim() || root === "/") return fail("set a root folder in the plugin's settings");
	if (settings.levels.length === 0) return fail("set at least one folder level in the plugin's settings");
	const rules: FolderRule[] = [];
	for (const line of settings.exceptions.filter((l) => l.trim())) {
		const parsed = parseException(line);
		if (typeof parsed === "string") return fail(`exception "${line}": ${parsed}`);
		rules.push(parsed);
	}
	rules.push({ when: {}, folders: settings.levels });

	let enumerations: EnumerationSpec | null = null;
	const enumPath = settings.enumerationsPath.trim();
	if (settings.createFromEnumerations && enumPath) {
		const file = app.vault.getAbstractFileByPath(normalizePath(enumPath));
		if (!(file instanceof TFile)) return fail(`enumerations file not found: ${enumPath}`);
		enumerations = parseEnumerations(await app.vault.cachedRead(file));
	}
	return { root, rules, enumerations, archiveRoot: archiveRootOf(app), cardLayout: settings.cardLayout !== false };
}

/**
 * TaskNotes' archive folder, if it moves archived tasks there and back. A
 * folder template ("{{project}}"...) is TaskNotes' own routing, so it's left
 * to TaskNotes rather than second-guessed.
 */
function archiveRootOf(app: App): string | null {
	const settings = taskNotesSettings(app);
	const folder = settings.archiveFolder?.trim();
	if (settings.moveArchivedTasks !== true || !folder || folder.includes("{{")) return null;
	return normalizePath(folder);
}

/** TaskNotes' settings, as far as this plugin needs them. Not public API; defaults cover their absence. */
type TaskNotesSettingsLike = {
	taskTag?: string;
	fieldMapping?: { archiveTag?: string };
	moveArchivedTasks?: boolean;
	archiveFolder?: string;
};

export function taskNotesSettings(app: App): TaskNotesSettingsLike {
	const plugins = (app as unknown as { plugins?: { plugins?: Record<string, { settings?: TaskNotesSettingsLike }> } })
		.plugins?.plugins;
	return plugins?.tasknotes?.settings ?? {};
}

/** A frontmatter value as plain strings: lists flattened, "[[Path|Alias]]" links reduced to the note's name. */
export function valuesOf(raw: unknown): string[] {
	const list = Array.isArray(raw) ? raw : raw === null || raw === undefined ? [] : [raw];
	return list
		.map((value) => String(value).trim())
		.map((value) => {
			const link = /^\[\[([^\]|#]*)/.exec(value);
			const target = link ? link[1].trim() : value;
			return target.split("/").pop() ?? target;
		})
		.filter((value) => value.length > 0);
}

/** A value made safe as one folder name: no path separators or characters Windows/iOS reject. */
function folderName(value: string): string {
	return value
		.replace(/[\\/:*?"<>|]/g, "-")
		.replace(/^[.\s]+|[.\s]+$/g, "")
		.trim();
}

/** Whether `rule` applies to a note with these values. A condition on a value not known yet doesn't match. */
function ruleMatches(rule: FolderRule, values: (property: string) => string[]): boolean {
	return Object.entries(rule.when).every(([property, accepted]) => {
		const wanted = accepted.map((v) => v.toLowerCase());
		return values(property).some((value) => wanted.includes(value.toLowerCase()));
	});
}

export function isUnder(path: string, root: string): boolean {
	return path === root || path.startsWith(`${root}/`);
}

export const parentOf = (path: string) => (path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "");

/** Whether `file` is a TaskNotes task (by its task tag), and whether it's archived; null if it isn't a task. */
export function taskState(app: App, file: TFile): { archived: boolean } | null {
	const cache = app.metadataCache.getFileCache(file);
	if (!cache) return null;
	const tags = (getAllTags(cache) ?? []).map((tag) => tag.replace(/^#/, "").toLowerCase());
	const settings = taskNotesSettings(app);
	const taskTag = (settings.taskTag || "task").replace(/^#/, "").toLowerCase();
	if (!tags.includes(taskTag)) return null;
	const archiveTag = (settings.fieldMapping?.archiveTag || "archived").replace(/^#/, "").toLowerCase();
	return { archived: tags.includes(archiveTag) };
}

/**
 * `folder` spelled the way the vault already spells it, level by level: on
 * Windows and macOS "Administrative" and "administrative" are one folder, so
 * a note whose value differs only in case must land in the existing one, not
 * try to create a second.
 */
function matchExistingCase(app: App, folder: string): string {
	let resolved = "";
	for (const part of folder.split("/")) {
		const parent = resolved ? app.vault.getAbstractFileByPath(resolved) : app.vault.getRoot();
		const existing =
			parent instanceof TFolder
				? parent.children.find((child) => child instanceof TFolder && child.name.toLowerCase() === part.toLowerCase())
				: undefined;
		const name = existing ? existing.name : part;
		resolved = resolved ? `${resolved}/${name}` : name;
	}
	return resolved;
}

/**
 * Where `file` belongs under `rules`, or why it's left alone; null if it
 * isn't a task in the tree. Active tasks are filed under the root; archived
 * ones, when TaskNotes moves archived tasks, under the archive folder by the
 * same levels — TaskNotes moves a task there flat on archiving (and back to
 * the root on unarchiving), and this takes it the rest of the way.
 */
function targetFolder(
	app: App,
	file: TFile,
	rules: FolderRules,
	cards: CardIndex | null
): { folder: string; base?: string } | { skip: string } | null {
	const underRoot = isUnder(file.path, rules.root);
	const underArchive = rules.archiveRoot !== null && isUnder(file.path, rules.archiveRoot);
	if (!underRoot && !underArchive) return null;
	const cache = app.metadataCache.getFileCache(file);
	if (!cache) return { skip: "not indexed yet" };
	const state = taskState(app, file);
	if (!state) return null;
	let base: string;
	if (state.archived) {
		if (rules.archiveRoot === null) return { skip: "archived" };
		base = rules.archiveRoot;
	} else {
		// Unarchived but still in the archive: TaskNotes is moving it back.
		if (!underRoot) return null;
		base = rules.root;
	}

	const frontmatter = (cache.frontmatter ?? {}) as Record<string, unknown>;
	if (cards) {
		// data/ and reference/ hold material, not cards: never touched.
		const inside = file.path.slice((underRoot ? rules.root : (rules.archiveRoot as string)).length + 1).split("/");
		if (inside.slice(0, -1).some((part) => KEEP_OUT.includes(part.toLowerCase()))) return null;
	}
	// With the card layout a rule needs a value for every one of its levels: a
	// People task with no person is filed by its card like any other.
	const complete = (rule: FolderRule) => !cards || rule.folders.every((p) => folderName(valuesOf(frontmatter[p])[0] ?? ""));
	const rule = rules.rules.find(
		(candidate) => ruleMatches(candidate, (p) => valuesOf(frontmatter[p])) && complete(candidate)
	);
	if (!rule) return cards ? null : { skip: "no rule matches" };
	const segments: string[] = [];
	for (const property of rule.folders) {
		const name = folderName(valuesOf(frontmatter[property])[0] ?? "");
		if (!name) break; // missing value: stop at the level above
		segments.push(name);
	}
	const levelsFolder = matchExistingCase(app, normalizePath([base, ...segments].join("/")));
	// Only the plain levels get the card subfolder; an exception (People) is flat.
	if (!cards || rule !== rules.rules[rules.rules.length - 1]) return { folder: levelsFolder, base: cards ? levelsFolder : undefined };
	const sub = cardSubfolder(file.basename, cards);
	return {
		folder: sub ? matchExistingCase(app, normalizePath(`${levelsFolder}/${sub}`)) : levelsFolder,
		base: levelsFolder,
	};
}

// Folders under the root that hold material rather than cards.
const KEEP_OUT = ["data", "reference"];

// The card layout's own subfolders of a focus folder: never removed for being empty.
const LAYOUT_FOLDERS = ["tasks", "components", "_inbox", "data", "reference"];

/** What the card layout needs to know of a card: its priority, and the names its projects field links to. */
interface CardInfo {
	priority: string;
	projects: string[];
}
type CardIndex = Map<string, CardInfo>;

/** Every task note under the task or archive root, by note name — a card's parents are found by name. */
function buildCardIndex(app: App, rules: FolderRules): CardIndex {
	const index: CardIndex = new Map();
	for (const file of app.vault.getMarkdownFiles()) {
		if (!isUnder(file.path, rules.root) && !(rules.archiveRoot !== null && isUnder(file.path, rules.archiveRoot))) continue;
		if (!taskState(app, file)) continue;
		const frontmatter = (app.metadataCache.getFileCache(file)?.frontmatter ?? {}) as Record<string, unknown>;
		const raw = frontmatter.projects;
		const links = (Array.isArray(raw) ? raw : raw === undefined || raw === null ? [] : [raw])
			.map((value) => String(value).trim())
			.filter((value) => value.startsWith("[["));
		index.set(file.basename, {
			priority: (valuesOf(frontmatter.priority)[0] ?? "").toLowerCase(),
			projects: valuesOf(links),
		});
	}
	return index;
}

/**
 * The folder, below domain/focus, a card belongs in ("" for the focus folder
 * itself), by its priority:
 *  - system: the focus folder.
 *  - component: components/<card>.
 *  - periodic, event, scheduled, reference: components/<component> for the
 *    first component its projects link to, else the focus folder.
 *  - capture, future: _inbox.
 *  - initiative: tasks/<card>.
 *  - anything else (administration): tasks/<top of its projects chain>, else tasks.
 * The top of the chain: follow projects upward past system and component
 * cards and take the highest initiative; a cycle in the links ends the walk.
 */
function cardSubfolder(name: string, cards: CardIndex): string {
	const priority = cards.get(name)?.priority ?? "";
	const isComponent = (n: string) => cards.get(n)?.priority === "component";
	const top = (n: string, seen: string[]): string | null => {
		for (const parent of cards.get(n)?.projects ?? []) {
			if (seen.includes(parent)) continue;
			const info = cards.get(parent);
			if (info?.priority === "initiative") return top(parent, [...seen, n]) ?? parent;
			if (info && info.priority !== "system" && info.priority !== "component") {
				const found = top(parent, [...seen, n]);
				if (found) return found;
			}
		}
		return null;
	};
	const safe = (value: string) => folderName(value);
	switch (priority) {
		case "system":
			return "";
		case "component":
			return `components/${safe(name)}`;
		case "periodic":
		case "event":
		case "scheduled":
		case "reference": {
			const component = (cards.get(name)?.projects ?? []).find(isComponent);
			return component ? `components/${safe(component)}` : "";
		}
		case "capture":
		case "future":
			return "_inbox";
		case "initiative":
			return `tasks/${safe(name)}`;
		default: {
			const found = top(name, []);
			return found ? `tasks/${safe(found)}` : "tasks";
		}
	}
}

/** Declared values for `property`, narrowed by the value of the level above it — the same reading the pivot view uses. */
function declaredValues(spec: EnumerationSpec, property: string, parentValue: string | undefined): string[] {
	const entry = spec[property];
	if (!entry) return [];
	if (Array.isArray(entry)) return entry;
	if (parentValue === undefined) return entry[""] ?? [];
	const key = Object.keys(entry).find((k) => k.toLowerCase() === parentValue.toLowerCase());
	return key === undefined ? [] : entry[key];
}

/**
 * Every folder the enumerations declare: each rule's levels walked through
 * their declared values, keeping a folder only where that rule is the one a
 * note there would follow. A level with nothing declared ends the walk —
 * person isn't enumerated, so People folders get made but not people's.
 */
function declaredFolders(rules: FolderRules): string[] {
	const spec = rules.enumerations;
	if (!spec) return [];
	const out = new Set<string>();
	rules.rules.forEach((rule, ruleIndex) => {
		const walk = (depth: number, known: Record<string, string>, segments: string[]) => {
			if (depth > 0) {
				// Only where this rule is the first whose conditions the values
				// so far satisfy (a condition on a level not reached yet can't
				// be). The walk goes on regardless: an exception's condition can
				// sit deeper down — focus=People under each domain.
				const first = rules.rules.findIndex((candidate) =>
					ruleMatches(candidate, (p) => (known[p] === undefined ? [] : [known[p]]))
				);
				if (first === ruleIndex) out.add(normalizePath([rules.root, ...segments].join("/")));
			}
			if (depth >= rule.folders.length) return;
			const property = rule.folders[depth];
			const parent = depth > 0 ? known[rule.folders[depth - 1]] : undefined;
			for (const value of declaredValues(spec, property, parent)) {
				const name = folderName(value);
				if (name) walk(depth + 1, { ...known, [property]: value }, [...segments, name]);
			}
		};
		walk(0, {}, []);
	});
	return [...out];
}

/** Every move the rules call for across the root — or just for `only`, one note that changed. */
export function planMoves(app: App, rules: FolderRules, only?: TFile): FolderPlan {
	const plan: FolderPlan = {
		root: rules.root,
		moves: [],
		skipped: [],
		createFolders: [],
		keepEmpty: rules.enumerations !== null,
	};
	if (!only) {
		plan.createFolders = declaredFolders(rules)
			.map((folder) => matchExistingCase(app, folder))
			.filter((folder) => !(app.vault.getAbstractFileByPath(folder) instanceof TFolder))
			.sort();
	}
	const archiveRoot = rules.archiveRoot;
	const files = only
		? [only]
		: app.vault
				.getMarkdownFiles()
				.filter((file) => isUnder(file.path, rules.root) || (archiveRoot !== null && isUnder(file.path, archiveRoot)));
	const cards = rules.cardLayout ? buildCardIndex(app, rules) : null;
	const claimed = new Set<string>();
	for (const file of files) {
		const target = targetFolder(app, file, rules, cards);
		if (!target) continue;
		if ("skip" in target) {
			if (target.skip !== "archived") plan.skipped.push({ file, reason: target.skip });
			continue;
		}
		const to = normalizePath(`${target.folder}/${file.name}`);
		if (to.toLowerCase() === file.path.toLowerCase()) continue;
		// Two notes with one name can't share a folder: leave the second where it is.
		const occupied = app.vault.getAbstractFileByPath(to);
		if ((occupied && occupied !== file) || claimed.has(to.toLowerCase())) {
			plan.skipped.push({ file, reason: `a note named “${file.name}” is already in ${target.folder}` });
			continue;
		}
		claimed.add(to.toLowerCase());
		plan.moves.push({ file, from: file.path, to, base: target.base });
	}
	plan.moves.sort((a, b) => a.to.localeCompare(b.to));
	return plan;
}

async function ensureFolder(app: App, folder: string): Promise<void> {
	let path = "";
	for (const part of folder.split("/")) {
		path = path ? `${path}/${part}` : part;
		if (!app.vault.getAbstractFileByPath(path)) await app.vault.createFolder(path);
	}
}

/** Removes `folder` and then its parents while they're empty, stopping at `root`. */
export async function pruneEmpty(app: App, folder: string, root: string, keepTop: string[] = []): Promise<void> {
	let path = folder;
	while (path !== root && isUnder(path, root)) {
		// A named folder straight under the root stays even when empty.
		if (parentOf(path) === root && keepTop.includes(path.slice(root.length + 1).toLowerCase())) return;
		const node = app.vault.getAbstractFileByPath(path);
		if (!(node instanceof TFolder) || node.children.length > 0) return;
		await app.vault.delete(node);
		path = parentOf(path);
	}
}

/**
 * Creates the plan's folders, then carries out its moves; returns the moves
 * that happened, for undo. Folders a move leaves empty are removed — unless
 * the folders come from enumerations, where an empty one is still a place to
 * file into.
 */
export async function applyPlan(app: App, plan: Pick<FolderPlan, "root" | "moves" | "createFolders" | "keepEmpty">): Promise<PlannedMove[]> {
	for (const folder of plan.createFolders) {
		try {
			await ensureFolder(app, folder);
		} catch (error) {
			console.error(`[tasknotes-enhanced] Couldn't create ${folder}`, error);
		}
	}
	const done: PlannedMove[] = [];
	for (const move of plan.moves) {
		// The note may have moved or gone since the plan was made.
		if (move.file.path !== move.from || app.vault.getAbstractFileByPath(move.to)) continue;
		try {
			await ensureFolder(app, parentOf(move.to));
			await app.fileManager.renameFile(move.file, move.to);
			done.push(move);
		} catch (error) {
			console.error(`[tasknotes-enhanced] Couldn't move ${move.from} to ${move.to}`, error);
		}
	}
	// Folders a move empties go — all the way up to the root, unless the folders
	// are declared by enumerations; the card layout's subfolders (components/x,
	// tasks/x) are never declared, so those go either way, up to the levels' folder.
	for (const move of done) {
		const from = parentOf(move.from);
		const stop = move.base && isUnder(from, move.base) ? move.base : plan.keepEmpty ? null : plan.root;
		// Under a focus folder, the standard subfolders are part of the layout
		// and stay even when empty; only the per-card folders inside them go.
		if (stop !== null) await pruneEmpty(app, from, stop, stop === move.base ? LAYOUT_FOLDERS : []);
	}
	return done;
}

/** Puts back what applyPlan moved, where each note is still where it was moved to. */
export async function undoMoves(app: App, moves: PlannedMove[], root: string, keepEmpty: boolean): Promise<number> {
	const reversed = moves
		.filter((move) => move.file.path === move.to)
		.map((move) => ({ file: move.file, from: move.to, to: move.from, base: move.base }));
	return (await applyPlan(app, { root, moves: reversed, createFolders: [], keepEmpty })).length;
}

/** The dry run: every folder to create, every planned move and every skip, to look over before anything changes. */
export class FolderPreviewModal extends Modal {
	constructor(
		app: App,
		private plan: FolderPlan,
		private onApply: () => void
	) {
		super(app);
	}

	onOpen(): void {
		const { contentEl, plan } = this;
		const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;
		this.setTitle("Organize task folders");
		const changes = plan.moves.length + plan.createFolders.length;
		if (changes === 0) {
			contentEl.createEl("p", { text: "Every task note is already where the settings put it, and every folder exists." });
		}
		if (plan.createFolders.length > 0) {
			contentEl.createEl("p", { text: `${plural(plan.createFolders.length, "folder")} to create, from the enumerations:` });
			const list = contentEl.createDiv({ cls: "pivot-organize__list" });
			for (const folder of plan.createFolders) {
				list.createDiv({ cls: "pivot-organize__row" }).createSpan({ cls: "pivot-organize__path", text: folder });
			}
		}
		if (plan.moves.length > 0) {
			contentEl.createEl("p", {
				text: `${plural(plan.moves.length, "note")} to move. Links to them are updated if "Automatically update internal links" is on.`,
			});
			const list = contentEl.createDiv({ cls: "pivot-organize__list" });
			for (const move of plan.moves) {
				const row = list.createDiv({ cls: "pivot-organize__row" });
				row.createSpan({ cls: "pivot-organize__name", text: move.file.basename });
				row.createSpan({ cls: "pivot-organize__path", text: `${parentOf(move.from)} → ${parentOf(move.to)}` });
			}
		}
		if (plan.skipped.length > 0) {
			contentEl.createEl("p", { text: `Left where they are (${plan.skipped.length}):` });
			const list = contentEl.createDiv({ cls: "pivot-organize__list" });
			for (const skip of plan.skipped) {
				const row = list.createDiv({ cls: "pivot-organize__row" });
				row.createSpan({ cls: "pivot-organize__name", text: skip.file.basename });
				row.createSpan({ cls: "pivot-organize__path", text: skip.reason });
			}
		}
		const buttons = contentEl.createDiv({ cls: "modal-button-container" });
		if (changes > 0) {
			const parts = [
				plan.createFolders.length > 0 ? `create ${plural(plan.createFolders.length, "folder")}` : "",
				plan.moves.length > 0 ? `move ${plural(plan.moves.length, "note")}` : "",
			].filter(Boolean);
			const label = parts.join(", ");
			buttons
				.createEl("button", { cls: "mod-cta", text: label.charAt(0).toUpperCase() + label.slice(1) })
				.addEventListener("click", () => {
					this.close();
					this.onApply();
				});
		}
		buttons.createEl("button", { text: changes > 0 ? "Cancel" : "Close" }).addEventListener("click", () => this.close());
	}

	onClose(): void {
		this.contentEl.empty();
	}
}
