import { App, Menu, Modal, Notice, Platform, TFile, setIcon } from "obsidian";
import { attachChecklistOpener } from "./checklist";
import { onLongPress } from "./touch";
import { markDone } from "./statusShortcut";
import { PIVOT_VIEW_TYPE } from "./types";
import type { FoldContext, KanbanViewInstance, QuickFilterDef, TaskInfo } from "./types";

/**
 * A genuine N-level pivot table: `rows` and `columns` are each ordered lists
 * of property ids. Rendered as a real CSS grid — a fixed, indented row-label
 * sidebar on the left, spanning column headers across the top (an outer
 * column value's header spans all of its descendant leaf columns, same
 * pivot-table convention as e.g. Excel), and the actual matching task cards
 * at the row-leaf × column-leaf intersection. Every node on either axis, at
 * any depth, is independently collapsible.
 */

export interface PathSegment {
	propertyId: string;
	value: string;
}

export interface PivotAxisNode {
	propertyId: string;
	value: string;
	tasks: TaskInfo[];
	count: number; // fixed at build time; stays accurate even once collapsed
	children: PivotAxisNode[] | null; // null once past the last configured level
}

function stripPropertyPrefix(propertyId: string): string {
	return propertyId.replace(/^(note\.|file\.|task\.)/, "");
}

/**
 * A property's raw frontmatter value on the note at `path`, under the user's
 * mapped field name first, then the plain one. Undefined if it has neither.
 */
function readFrontmatterValue(instance: KanbanViewInstance, path: string, clean: string): unknown {
	const file = instance.plugin.app.vault.getAbstractFileByPath(path);
	const frontmatter =
		file instanceof TFile ? instance.plugin.app.metadataCache.getFileCache(file)?.frontmatter : undefined;
	if (!frontmatter) return undefined;
	const userField = instance.plugin.fieldMapper?.toUserField
		? instance.plugin.fieldMapper.toUserField(clean)
		: clean;
	if (Object.prototype.hasOwnProperty.call(frontmatter, userField)) return frontmatter[userField];
	if (Object.prototype.hasOwnProperty.call(frontmatter, clean)) return frontmatter[clean];
	return undefined;
}

function readPropertyValues(instance: KanbanViewInstance, task: TaskInfo, propertyId: string): string[] {
	const clean = stripPropertyPrefix(propertyId);
	let raw = readFrontmatterValue(instance, task.path, clean);
	if (raw === undefined) raw = (task as Record<string, unknown>)[clean];

	if (raw === null || raw === undefined || raw === "") return ["None"];
	if (Array.isArray(raw)) {
		if (instance.explodeListColumns === false) {
			const joined = raw.map((v) => String(v)).join(", ");
			return [joined.length > 0 ? joined : "None"];
		}
		const values = raw.map((v) => String(v)).filter((v) => v.length > 0);
		return values.length > 0 ? values : ["None"];
	}
	return [String(raw)];
}

// ---------------------------------------------------------------------------
// Quick filters — a toggleable filter bar independent of Bases' own filters:
// YAML (applied by Bases' query engine before any view sees the data, so we
// can't dynamically rewrite it at runtime). This is a plain post-filter on
// the already-resolved task list, ANDing every currently-active toggle.
// ---------------------------------------------------------------------------

function taskMatchesQuickFilter(instance: KanbanViewInstance, task: TaskInfo, filter: QuickFilterDef): boolean {
	const values = readPropertyValues(instance, task, filter.property);
	const isEmpty = values.length === 0 || (values.length === 1 && values[0] === "None");
	const target = filter.value ?? "";
	switch (filter.operator) {
		case "=":
			return !isEmpty && values.includes(target);
		case "!=":
			return isEmpty || !values.includes(target);
		case "isEmpty":
			return isEmpty;
		case "isNotEmpty":
			return !isEmpty;
		case "contains":
			return !isEmpty && values.some((v) => v.toLowerCase().includes(target.toLowerCase()));
		case "notContains":
			return isEmpty || !values.some((v) => v.toLowerCase().includes(target.toLowerCase()));
		default:
			return true;
	}
}

function applyQuickFilters(instance: KanbanViewInstance, tasks: TaskInfo[]): TaskInfo[] {
	const defs = instance.__pivotQuickFilters ?? [];
	const active = instance.__pivotActiveQuickFilters ?? new Set<string>();
	const activeDefs = defs.filter((def) => active.has(def.label));
	if (activeDefs.length === 0) return tasks;
	return tasks.filter((task) => activeDefs.every((def) => taskMatchesQuickFilter(instance, task, def)));
}

/**
 * The same test TaskNotes itself uses for task.archived: the task's tags
 * include the configured archive tag. task.archived is normally set already;
 * the tag check covers a task object that arrived without it.
 */
function isArchived(instance: KanbanViewInstance, task: TaskInfo): boolean {
	if (task.archived === true) return true;
	const normalize = (tag: string) => tag.replace(/^#/, "").toLowerCase();
	const archiveTag = normalize(instance.plugin.fieldMapper?.toUserField?.("archiveTag") || "archived");
	return Array.isArray(task.tags) && task.tags.some((tag) => normalize(String(tag)) === archiveTag);
}

/**
 * Read from the same status property the grid buckets by, so what's hidden is
 * exactly what the status column would have shown as done: a literal "done"
 * (any case), or any status TaskNotes itself marks as completed.
 */
function isDone(instance: KanbanViewInstance, task: TaskInfo): boolean {
	const statusField = instance.plugin.fieldMapper?.toUserField?.("status") || "status";
	return readPropertyValues(instance, task, statusField).some(
		(value) => value.toLowerCase() === "done" || instance.plugin.statusManager?.isCompletedStatus?.(value) === true
	);
}

/** "[[Path|Alias]]", "[[Path#Heading]]", "[Text](Path)" or a bare name → the link path to resolve. */
function linkPathOf(entry: string): string {
	const wiki = /^\[\[([^\]|#]*)/.exec(entry);
	if (wiki) return wiki[1].trim();
	const markdown = /^\[[^\]]*\]\(([^)#]*)/.exec(entry);
	if (!markdown) return entry;
	try {
		return decodeURI(markdown[1].trim());
	} catch {
		return markdown[1].trim();
	}
}

/**
 * "Show only projects" keeps a task only if it has a subtask and is itself
 * either top-level — an empty projects list — or directly under an
 * initiative, i.e. one of its projects has priority "initiative". Subtasks,
 * standalone tasks and projects nested under ordinary projects all go.
 */
function isProjectLevel(instance: KanbanViewInstance, task: TaskInfo): boolean {
	if (!(instance.plugin.projectSubtasksService?.isTaskUsedAsProjectSync?.(task.path) ?? false)) return false;
	// Raw, not via readPropertyValues: with "Join lists" on that joins the
	// list into one string, which no longer resolves as a link.
	const raw = readFrontmatterValue(instance, task.path, "projects") ?? task.projects;
	const entries = (Array.isArray(raw) ? raw : raw === null || raw === undefined ? [] : [raw])
		.map((entry) => String(entry).trim())
		.filter((entry) => entry.length > 0);
	if (entries.length === 0) return true;
	return entries.some((entry) => {
		const parent = instance.plugin.app.metadataCache.getFirstLinkpathDest(linkPathOf(entry), task.path);
		const priority = parent ? readFrontmatterValue(instance, parent.path, "priority") : undefined;
		return (Array.isArray(priority) ? priority : [priority]).some(
			(value) => typeof value === "string" && value.trim().toLowerCase() === "initiative"
		);
	});
}

/** A card's priority values, lower-cased (the vault stores the card kind there). */
function priorityValues(instance: KanbanViewInstance, path: string): string[] {
	const priority = readFrontmatterValue(instance, path, "priority");
	return (Array.isArray(priority) ? priority : [priority])
		.filter((value): value is string => typeof value === "string")
		.map((value) => value.trim().toLowerCase());
}

const PROJECT_PARENT_KINDS = new Set(["initiative", "component"]);

/**
 * "Show projects" / "Show tasks". A top-level project is an initiative or
 * component, or a card with subtasks that has no parent or is directly under an
 * initiative or component. An intermediate project is any other card with
 * subtasks. Everything else is a task. A parent link that doesn't resolve
 * counts as neither initiative nor component.
 */
type ProjectKind = "top" | "intermediate" | null;

function projectKind(instance: KanbanViewInstance, task: TaskInfo): ProjectKind {
	if (priorityValues(instance, task.path).some((kind) => PROJECT_PARENT_KINDS.has(kind))) return "top";
	// Raw, not via readPropertyValues: "Join lists" would join the links.
	const raw = readFrontmatterValue(instance, task.path, "projects") ?? task.projects;
	const entries = (Array.isArray(raw) ? raw : raw === null || raw === undefined ? [] : [raw])
		.map((entry) => String(entry).trim())
		.filter((entry) => entry.length > 0);
	// No subtasks: a task, parent or not (no parent makes it a pure task).
	if (!(instance.plugin.projectSubtasksService?.isTaskUsedAsProjectSync?.(task.path) ?? false)) return null;
	if (entries.length === 0) return "top";
	const underInitiativeOrComponent = entries.some((entry) => {
		const parent = instance.plugin.app.metadataCache.getFirstLinkpathDest(linkPathOf(entry), task.path);
		return parent ? priorityValues(instance, parent.path).some((kind) => PROJECT_PARENT_KINDS.has(kind)) : false;
	});
	return underInitiativeOrComponent ? "top" : "intermediate";
}

export const PROJECT_LEVEL_KEY = "showProjectsLevel";
export type ProjectLevelMode = "all" | "top" | "intermediate";
const PROJECT_LEVEL_MODES: { mode: ProjectLevelMode; label: string }[] = [
	{ mode: "all", label: "All projects" },
	{ mode: "top", label: "Top-level" },
	{ mode: "intermediate", label: "Intermediate" },
];

export function readProjectLevelMode(value: unknown): ProjectLevelMode {
	return value === "top" || value === "intermediate" ? value : "all";
}

/**
 * "Show tasks" sub-filter. A sub-task links to at least one parent that is
 * not an initiative, component or system card (i.e. to a project); a pure
 * task links only to those. Unresolved links don't count as projects.
 */
export const TASK_LINK_KEY = "showTasksLink";
export type TaskLinkMode = "all" | "linked" | "unlinked";
const TASK_LINK_MODES: { mode: TaskLinkMode; label: string }[] = [
	{ mode: "all", label: "All tasks" },
	{ mode: "linked", label: "Sub-tasks" },
	{ mode: "unlinked", label: "Pure tasks" },
];
const NON_PROJECT_PARENT_KINDS = new Set(["initiative", "component", "system"]);

export function readTaskLinkMode(value: unknown): TaskLinkMode {
	return value === "linked" || value === "unlinked" ? value : "all";
}

function isProjectLinked(instance: KanbanViewInstance, task: TaskInfo): boolean {
	const raw = readFrontmatterValue(instance, task.path, "projects") ?? task.projects;
	const entries = (Array.isArray(raw) ? raw : raw === null || raw === undefined ? [] : [raw])
		.map((entry) => String(entry).trim())
		.filter((entry) => entry.length > 0);
	return entries.some((entry) => {
		const parent = instance.plugin.app.metadataCache.getFirstLinkpathDest(linkPathOf(entry), task.path);
		return parent ? !priorityValues(instance, parent.path).some((kind) => NON_PROJECT_PARENT_KINDS.has(kind)) : false;
	});
}

/**
 * The task-visibility options — post-filters like the quick filters, but
 * built in rather than configured per view. Archived and done tasks are
 * dropped unless "Show Archived" / "Show Done" is on. "Hide projects" drops
 * every task that has a subtask, going by TaskNotes' own project index (the
 * one behind the folder icon on its cards), so a task counts as a project
 * whether or not its subtasks are in this view; "Show only projects" keeps
 * only those, as far up as an initiative (see isProjectLevel).
 */
function applyOptionFilters(instance: KanbanViewInstance, tasks: TaskInfo[]): TaskInfo[] {
	const hideArchived = instance.__pivotShowArchived !== true;
	const hideDone = instance.__pivotShowDone !== true;
	const projectIndex = instance.__pivotHideProjects === true ? instance.plugin.projectSubtasksService : undefined;
	const onlyProjects = instance.__pivotShowOnlyProjects === true;
	const showProjects = instance.__pivotShowProjects === true;
	const showTasks = instance.__pivotShowTasks === true;
	const linkMode = showTasks ? (instance.__pivotTaskLinkMode ?? "all") : "all";
	const levelMode = instance.__pivotProjectLevelMode ?? "all";
	const hideFuture = instance.__pivotHideFuture === true;
	if (!hideArchived && !hideDone && !projectIndex && !onlyProjects && !showProjects && !showTasks && !hideFuture)
		return tasks;
	const kindMatches = (task: TaskInfo): boolean => {
		if (!showProjects && !showTasks) return true;
		const kind = projectKind(instance, task);
		if (showTasks) return kind === null;
		return kind !== null && (levelMode === "all" || kind === levelMode);
	};
	return tasks.filter(
		(task) =>
			!(hideArchived && isArchived(instance, task)) &&
			!(hideDone && isDone(instance, task)) &&
			!(hideFuture && priorityValues(instance, task.path).includes("future")) &&
			!(projectIndex?.isTaskUsedAsProjectSync?.(task.path) ?? false) &&
			!(onlyProjects && !isProjectLevel(instance, task)) &&
			kindMatches(task) &&
			(linkMode === "all" || isProjectLinked(instance, task) === (linkMode === "linked"))
	);
}

export type QuickFilterToggleHandler = (label: string) => void;

/**
 * Swaps the row and column hierarchies, permanently (straight into the
 * rows/columns config, same as dragging the level chips). Everything keyed
 * by axis moves across with them — disabled levels, manual value orders and
 * collapse state would all point at the wrong axis otherwise. Hidden
 * coordinates don't need moving: they're keyed by property and value, which
 * transposing doesn't change.
 *
 * Transpose is a toggle: __pivotTransposed flips with every swap, so Reset
 * can tell whether the axes need swapping back. The caller re-renders.
 */
function swapAxes(instance: KanbanViewInstance): void {
	const rows = instance.__pivotRows ?? [];
	const columns = instance.__pivotColumns ?? [];
	instance.__pivotRows = columns;
	instance.__pivotColumns = rows;
	instance.config?.set("rows", columns);
	instance.config?.set("columns", rows);

	const disabledRows = instance.__pivotDisabledRowLevels ?? new Set<string>();
	const disabledColumns = instance.__pivotDisabledColumnLevels ?? new Set<string>();
	instance.__pivotDisabledRowLevels = disabledColumns;
	instance.__pivotDisabledColumnLevels = disabledRows;
	instance.config?.set("disabledRowLevels", JSON.stringify([...disabledColumns]));
	instance.config?.set("disabledColumnLevels", JSON.stringify([...disabledRows]));

	const rowOrder = instance.__pivotRowOrder ?? {};
	const columnOrder = instance.__pivotColumnOrder ?? {};
	instance.__pivotRowOrder = columnOrder;
	instance.__pivotColumnOrder = rowOrder;
	instance.config?.set("rowOrder", JSON.stringify(columnOrder));
	instance.config?.set("columnOrder", JSON.stringify(rowOrder));

	const collapsed = instance.__pivotCollapsedPaths;
	if (collapsed) {
		instance.__pivotCollapsedPaths = new Set(
			[...collapsed].map((key) => {
				if (key.startsWith("R:")) return `C:${key.slice(2)}`;
				if (key.startsWith("C:")) return `R:${key.slice(2)}`;
				return key;
			})
		);
	}

	const foldColumns = instance.__pivotFoldColumnsBefore ?? "";
	setFoldAnchor(instance, "column", instance.__pivotFoldRowsBefore ?? "");
	setFoldAnchor(instance, "row", foldColumns);

	instance.__pivotTransposed = !instance.__pivotTransposed;
	instance.config?.set("transposed", instance.__pivotTransposed);
}

/**
 * Folds everything before the header at `anchor` (a pathKey) into one strip:
 * columns to its left, or rows above it. "" unfolds. Persisted, and only ever
 * a view convenience — unlike hiding a value, it leaves the tasks alone.
 */
function setFoldAnchor(instance: KanbanViewInstance, axis: "row" | "column", anchor: string): void {
	if (axis === "row") instance.__pivotFoldRowsBefore = anchor;
	else instance.__pivotFoldColumnsBefore = anchor;
	instance.config?.set(axis === "row" ? "foldRowsBefore" : "foldColumnsBefore", anchor);
}

// ---------------------------------------------------------------------------
// Reset — rewrites the whole view state at once, so it writes config and then
// asks for a full render rather than redrawing in place: several options are
// TaskNotes' own and only take effect once its readViewOptions runs again.
// ---------------------------------------------------------------------------

function setDisabledLevels(instance: KanbanViewInstance, axis: "row" | "column", levels: Set<string>): void {
	if (axis === "row") instance.__pivotDisabledRowLevels = levels;
	else instance.__pivotDisabledColumnLevels = levels;
	instance.config?.set(axis === "row" ? "disabledRowLevels" : "disabledColumnLevels", JSON.stringify([...levels]));
}

/**
 * Back to the default view: every row/column level on, transpose off, every
 * option off, nothing hidden, folded or collapsed. Collapse goes too because clicking
 * a header both collapses and hides it; clearing only the hidden set would
 * leave those headers collapsed, which reads as Reset doing nothing. Quick
 * filters are deliberately left alone — they choose which tasks to look at,
 * not how the board is laid out.
 */
function resetViewState(instance: KanbanViewInstance): void {
	setDisabledLevels(instance, "row", new Set());
	setDisabledLevels(instance, "column", new Set());
	if (instance.__pivotTransposed) swapAxes(instance);
	for (const option of OPTION_TOGGLES) instance.config?.set(option.key, false);
	instance.config?.set(TASK_LINK_KEY, "all");
	instance.config?.set(PROJECT_LEVEL_KEY, "all");
	instance.config?.set(HIDE_ADD_IN_COMPACT_KEY, "");
	setExcludedCoordinates(instance, new Set());
	setExcludedPaths(instance, []);
	setFoldAnchor(instance, "row", "");
	setFoldAnchor(instance, "column", "");
	instance.__pivotCollapsedPaths = new Set();
}

// ---------------------------------------------------------------------------
// "Hide [+]" follows Compact cols: a column packed as tightly as possible has
// no room for a "+" under every list, so the + buttons stay hidden while
// Compact cols is on, and outside it Hide [+] is however it was before. Once
// Hide [+] is clicked under Compact cols, that setting holds there and goes on
// holding after. readViewOptions works the result out from config, so nothing
// is written while rendering: every config write makes Obsidian rebuild the
// whole view, which mid-render pulls the board out from under itself and sets
// off another render.
// ---------------------------------------------------------------------------

/** "manual" once Hide [+] has been clicked under Compact cols, "" until then. */
export const HIDE_ADD_IN_COMPACT_KEY = "hideAddButtonCompact";

/** The Hide [+] chip was clicked: under Compact cols, its setting now applies there too. */
function noteAddButtonChoice(instance: KanbanViewInstance): void {
	if (instance.__pivotCompactColumnCells === true) instance.config?.set(HIDE_ADD_IN_COMPACT_KEY, "manual");
}

/** Compact cols switched either way: the next time it's on, the + buttons start hidden again. */
function forgetAddButtonChoice(instance: KanbanViewInstance): void {
	if (String(instance.config?.get(HIDE_ADD_IN_COMPACT_KEY) ?? "") !== "") {
		instance.config?.set(HIDE_ADD_IN_COMPACT_KEY, "");
	}
}

// ---------------------------------------------------------------------------
// Board state that has to outlive a rebuild. Obsidian rebuilds the view on
// every config write (it checks the view's type against the pivot type it was
// created for, and TaskNotes' view reports its own Kanban type), so anything
// kept on the view object itself resets whenever an option changes. The
// controller that does the rebuilding stays for as long as the board is open.
// ---------------------------------------------------------------------------

// fullScreen: the board covers the whole window (see setFullScreen); realFullScreen:
// we also put the window itself into full screen, so leaving must undo that too.
type BoardState = { controlsOpen: boolean; moveMode: boolean; fullScreen: boolean; realFullScreen: boolean };

const BOARD_STATES = new WeakMap<object, BoardState>();

function boardState(instance: KanbanViewInstance): BoardState {
	const key = (instance.queryController ?? instance.basesController ?? instance) as object;
	let state = BOARD_STATES.get(key);
	if (!state) {
		// Controls start open on desktop and folded on phones, where the
		// options bar takes up most of the screen.
		state = { controlsOpen: !Platform.isPhone, moveMode: false, fullScreen: false, realFullScreen: false };
		BOARD_STATES.set(key, state);
	}
	return state;
}

// ---------------------------------------------------------------------------
// View switcher — one chip per pivot view in the same .base file, doing
// exactly what picking that view from Bases' own view menu does. Each view
// keeps its own saved layout, so a "mode" is just another view: duplicate one
// from the Bases menu, set it up, and it gets a chip here.
// ---------------------------------------------------------------------------

/**
 * The QueryController internals the switcher needs. Not public API — the
 * controller is typed as an empty class — but they're the two things
 * Obsidian's own view menu uses: `query.views` (the parsed "views:" list of
 * the .base file) and selectView(). If a later Obsidian changes them, the
 * chips just don't render.
 */
type QueryControllerInternals = {
	selectView?: (name: string) => void;
	query?: { views?: { name?: unknown; type?: unknown }[] };
};

function renderViewGroup(instance: KanbanViewInstance, bar: HTMLElement): void {
	const controller = (instance.queryController ?? instance.basesController) as QueryControllerInternals | undefined;
	const views = controller?.query?.views;
	if (!controller || typeof controller.selectView !== "function" || !Array.isArray(views)) return;
	// Pivot views only: any other kind has no bar to switch back from.
	const names = views
		.filter((view) => view.type === PIVOT_VIEW_TYPE && typeof view.name === "string")
		.map((view) => view.name as string);
	if (names.length < 2) return;

	const current = instance.config?.name;
	const group = bar.createDiv({ cls: "pivot-level-group" });
	group.createSpan({ cls: "pivot-level-group__label", text: "VIEWS" });
	for (const name of names) {
		const chip = group.createEl("button", {
			cls: `pivot-quickfilter${name === current ? " is-active" : ""}`,
			text: name,
		});
		if (name !== current) chip.addEventListener("click", () => controller.selectView?.(name));
	}
}

/** Renders the quick-filter chips into an existing bar (shares the top row with the level groups and reset button). */
function renderQuickFilterGroup(
	instance: KanbanViewInstance,
	bar: HTMLElement,
	onToggle: QuickFilterToggleHandler
): void {
	const defs = instance.__pivotQuickFilters ?? [];
	if (defs.length === 0) return;
	const active = instance.__pivotActiveQuickFilters ?? new Set<string>();
	const group = bar.createDiv({ cls: "pivot-level-group" });
	group.createSpan({ cls: "pivot-level-group__label", text: "QUICK FILTERS" });
	for (const def of defs) {
		const isActive = active.has(def.label);
		const chip = group.createEl("button", {
			cls: `pivot-quickfilter${isActive ? " is-active" : ""}`,
			text: def.label,
		});
		chip.addEventListener("click", () => onToggle(def.label));
	}
}

// ---------------------------------------------------------------------------
// Level toggles — controls which configured row/column properties are part
// of the *effective* hierarchy (see getEffectiveAxisProperties). Visually a
// separate, grouped bar from quick filters: this changes the shape of the
// pivot table itself, not which tasks are shown.
// ---------------------------------------------------------------------------

export type LevelToggleHandler = (axis: "row" | "column", propertyId: string) => void;
/** newOrder is the full, saveable property list for that axis (rows/columns config), permanently reordered. */
export type LevelReorderHandler = (axis: "row" | "column", newOrder: string[]) => void;

type LevelDragState = { current: { axis: "row" | "column"; propertyId: string } | null };

function renderLevelGroup(
	instance: KanbanViewInstance,
	bar: HTMLElement,
	axis: "row" | "column",
	label: string,
	properties: readonly string[],
	levelDragState: LevelDragState,
	onToggle: LevelToggleHandler,
	onReorderLevel: LevelReorderHandler
): void {
	if (properties.length === 0) return;
	const disabled = axis === "row" ? instance.__pivotDisabledRowLevels : instance.__pivotDisabledColumnLevels;
	const group = bar.createDiv({ cls: "pivot-level-group" });
	group.createSpan({ cls: "pivot-level-group__label", text: label });
	for (const propertyId of properties) {
		const clean = stripPropertyPrefix(propertyId);
		const isOff = disabled?.has(clean) ?? false;
		const chip = group.createEl("button", {
			cls: `pivot-level-toggle${isOff ? " is-off" : ""}`,
			text: clean,
		});
		chip.addEventListener("click", () => onToggle(axis, clean));

		// Drag to permanently reorder the hierarchy itself (rows:/columns:
		// in the .base config), distinct from the click-to-toggle above and
		// from the header drag handles, which reorder *values* within one
		// level rather than the levels themselves.
		chip.setAttribute("draggable", "true");
		chip.addEventListener("dragstart", (event) => {
			event.stopPropagation();
			levelDragState.current = { axis, propertyId };
			chip.addClass("pivot-level-toggle--dragging");
		});
		chip.addEventListener("dragend", () => {
			levelDragState.current = null;
			chip.removeClass("pivot-level-toggle--dragging");
		});
		// Dropped on the chip's left half the level goes before it, on the right
		// half after — so it can go last.
		const clearMarks = () => chip.removeClass("pivot-insert--before", "pivot-insert--after");
		chip.addEventListener("dragover", (event) => {
			const dragged = levelDragState.current;
			if (!dragged || dragged.axis !== axis || dragged.propertyId === propertyId) return;
			event.preventDefault();
			const after = isAfterHalf(chip, event, "horizontal");
			chip.toggleClass("pivot-insert--after", after);
			chip.toggleClass("pivot-insert--before", !after);
		});
		chip.addEventListener("dragleave", clearMarks);
		chip.addEventListener("drop", (event) => {
			const dragged = levelDragState.current;
			clearMarks();
			if (!dragged || dragged.axis !== axis || dragged.propertyId === propertyId) return;
			event.preventDefault();
			event.stopPropagation();
			const after = isAfterHalf(chip, event, "horizontal");
			onReorderLevel(axis, reorderValue([...properties], dragged.propertyId, propertyId, after));
		});
	}
}

/**
 * Every boolean view option, mirrored as a chip so the common ones don't need
 * a trip through the view-settings panel. `fallback` must match the
 * registered default in main.ts — config.get() returns undefined until a
 * value has been explicitly set.
 */
type OptionToggle = {
	key: string;
	label: string;
	title: string;
	fallback: boolean;
	// Options that contradict this one: switching it on switches them off.
	excludes?: string[];
	// Runs when the chip is clicked, before the re-render.
	onToggle?: (instance: KanbanViewInstance) => void;
	// The state the chip shows, where that isn't simply the stored value.
	read?: (instance: KanbanViewInstance) => boolean;
	// Kept working (view settings, Reset) but left off the controls panel.
	hidden?: boolean;
};

const OPTION_TOGGLES: OptionToggle[] = [
	{ key: "ultraCompact", label: "Ultra compact", title: "Ultra compact cards (title only)", fallback: false },
	{ key: "hideEmptyColumns", label: "Hide empty cols", title: "Hide Empty Columns", fallback: false },
	{ key: "hideEmptySwimLanes", label: "Hide empty rows", title: "Hide Empty Rows", fallback: false },
	{ key: "hideNoneCoordinates", label: "Mask None", title: 'Mask "None" rows/columns', fallback: false },
	{
		key: "hideNoneOuterCoordinates",
		label: "Mask None (L1)",
		title: 'Mask "None" on the outermost row/column level only',
		fallback: false,
	},
	{
		key: "compactEmptyRowCells",
		label: "Compact rows",
		title: "Compact Rows (hide empty cells, breaks column alignment)",
		fallback: false,
	},
	{
		key: "compactEmptyColumnCells",
		label: "Compact cols",
		title: "Compact Columns (hide empty cells, breaks row alignment)",
		fallback: false,
		onToggle: forgetAddButtonChoice,
	},
	{
		key: "hideAddButton",
		label: "Hide [+]",
		title: "Hide the + add-task button under each list (on by default with Compact cols)",
		fallback: false,
		onToggle: noteAddButtonChoice,
		// On under Compact cols until clicked there (see readViewOptions).
		read: (instance) => instance.__pivotHideAddButton === true,
	},
	{
		key: "stackColumns",
		label: "Stack cols ↓",
		title: "Stack outer columns as separate tables, top to bottom",
		fallback: false,
	},
	{
		key: "stackRows",
		label: "Stack rows →",
		title: "Stack outer rows as separate tables, side by side (inside any column stacking)",
		fallback: false,
	},
	{ key: "listLayout", label: "List", title: "Nested sections instead of a grid", fallback: false },
	{
		key: "fitColumnWidth",
		label: "Fit columns",
		title: "Fit columns to content (up to Column Width)",
		fallback: false,
	},
	{
		key: "joinLists",
		label: "Join lists",
		title: "Show a list-valued property as one row/column for the whole list, not one per item",
		fallback: false,
	},
	{ key: "enableSearch", label: "Search", title: "Enable search box", fallback: false },
	{
		key: "showProjects",
		label: "Show projects",
		title: "Only projects: initiatives, components, and cards with subtasks",
		fallback: false,
		excludes: ["showTasks"],
	},
	{
		key: "showTasks",
		label: "Show tasks",
		title: "Only tasks that are not projects (see Show projects)",
		fallback: false,
		excludes: ["showProjects"],
	},
	// Hidden from the panel for now: they give unexpected results.
	{
		key: "hideTopLevelSubtasks",
		label: "Hide subtasks",
		title: "Hide top-level subtasks",
		fallback: false,
		hidden: true,
	},
	{
		key: "hideProjects",
		label: "Hide projects",
		title: "Hide tasks that have subtasks",
		fallback: false,
		excludes: ["showOnlyProjects"],
		hidden: true,
	},
	{
		key: "showOnlyProjects",
		label: "Show only projects",
		title: "Only tasks that have subtasks and are top-level or directly under an initiative",
		fallback: false,
		excludes: ["hideProjects"],
		hidden: true,
	},
	{ key: "showArchived", label: "Show Archived", title: "Show archived tasks", fallback: false },
	{ key: "showDone", label: "Show Done", title: "Show done tasks", fallback: false },
	{ key: "hideFuture", label: "Hide Future", title: "Hide cards whose priority is future", fallback: false },
];

function readOption(instance: KanbanViewInstance, option: OptionToggle): boolean {
	if (option.read) return option.read(instance);
	const raw = instance.config?.get(option.key);
	return raw === undefined ? option.fallback : raw === true;
}

/**
 * Writes straight to the view config and asks for a full re-render rather
 * than redrawing the grid in place: several of these (hide-empty, join
 * lists, search, subtasks) are TaskNotes' own options, read by its
 * readViewOptions, so they only take effect once its render runs again.
 */
function renderOptionToggleGroup(instance: KanbanViewInstance, bar: HTMLElement): void {
	const group = bar.createDiv({ cls: "pivot-level-group" });
	group.createSpan({ cls: "pivot-level-group__label", text: "OPTIONS" });
	for (const option of OPTION_TOGGLES) {
		if (option.hidden) continue;
		const value = readOption(instance, option);
		// An active filter with a cycle sub-chip is drawn as one fused pill
		// that never wraps apart.
		const cycle =
			value && option.key === "showTasks"
				? renderTaskLinkChip
				: value && option.key === "showProjects"
					? renderProjectLevelChip
					: undefined;
		const parent = cycle ? group.createDiv({ cls: "pivot-quickfilter-pair" }) : group;
		const chip = parent.createEl("button", {
			cls: `pivot-quickfilter${value ? " is-active" : ""}${cycle ? " has-cycle" : ""}`,
			text: option.label,
		});
		chip.setAttribute("title", option.title);
		chip.addEventListener("click", () => {
			instance.config?.set(option.key, !value);
			// Contradictory options together could only ever show an empty
			// board, so switching one on switches the other off.
			if (!value) for (const other of option.excludes ?? []) instance.config?.set(other, false);
			option.onToggle?.(instance);
			void instance.render?.();
		});
		cycle?.(instance, parent);
	}
}

/** Three-state chip after an active "Show projects": All projects → Top-level → Intermediate. */
function renderProjectLevelChip(instance: KanbanViewInstance, group: HTMLElement): void {
	const mode = readProjectLevelMode(instance.config?.get(PROJECT_LEVEL_KEY));
	const index = PROJECT_LEVEL_MODES.findIndex((entry) => entry.mode === mode);
	const chip = group.createEl("button", {
		cls: `pivot-quickfilter pivot-quickfilter--cycle${mode !== "all" ? " is-active" : ""}`,
		text: PROJECT_LEVEL_MODES[index].label,
	});
	chip.setAttribute(
		"title",
		"Projects shown: all; top-level (initiatives, components, and projects with no parent or directly under an initiative or component); or intermediate (projects under another project). Click to cycle."
	);
	chip.addEventListener("click", () => {
		instance.config?.set(PROJECT_LEVEL_KEY, PROJECT_LEVEL_MODES[(index + 1) % PROJECT_LEVEL_MODES.length].mode);
		void instance.render?.();
	});
}

/** Three-state chip after an active "Show tasks": All tasks → Sub-tasks → Pure tasks. */
function renderTaskLinkChip(instance: KanbanViewInstance, group: HTMLElement): void {
	const mode = readTaskLinkMode(instance.config?.get(TASK_LINK_KEY));
	const index = TASK_LINK_MODES.findIndex((entry) => entry.mode === mode);
	const chip = group.createEl("button", {
		cls: `pivot-quickfilter pivot-quickfilter--cycle${mode !== "all" ? " is-active" : ""}`,
		text: TASK_LINK_MODES[index].label,
	});
	chip.setAttribute(
		"title",
		"Tasks shown: all, sub-tasks (linked to a project), or pure tasks (linked only to initiatives, components or systems). Click to cycle."
	);
	chip.addEventListener("click", () => {
		instance.config?.set(TASK_LINK_KEY, TASK_LINK_MODES[(index + 1) % TASK_LINK_MODES.length].mode);
		void instance.render?.();
	});
}

/**
 * The single top bar: the view switcher, row/column level toggles (draggable
 * to reorder), the Transpose toggle, "Reset" (back to the default view — see
 * resetViewState), the quick-filter chips, and every boolean view option —
 * all one row, so none of them live in a separate bar. On a touch screen it
 * also carries the Move toggle; on a phone everything but the views, quick
 * filters and Move folds away behind one Controls button, since thirty-odd
 * chips would bury the board. Returns the bar, which freezes at the top of the
 * board above everything else that freezes.
 */
function renderTopBar(
	instance: KanbanViewInstance,
	container: HTMLElement,
	onToggleLevel: LevelToggleHandler,
	onReorderLevel: LevelReorderHandler,
	onToggleQuickFilter: QuickFilterToggleHandler,
	onShowCoordinate: (key: string) => void,
	dragState: DragState,
	rerender: () => void
): HTMLElement {
	const rowProps = instance.__pivotRows ?? [];
	const colProps = instance.__pivotColumns ?? [];

	const bar = container.createDiv({ cls: "pivot-level-bar" });
	// Not on mobile: the bar is long scrolled away by the time a switch is
	// wanted, and Bases' own view menu above the board does the same job.
	if (!instance.__pivotTouch) renderViewGroup(instance, bar);
	if (instance.__pivotTouch) renderMoveToggle(instance, bar, dragState, rerender);
	{
		// "Hide controls" folds everything after the quick filters, on every
		// platform. Open until clicked: switching an option rebuilds the view,
		// which mustn't fold them away mid-way through setting several.
		const state = boardState(instance);
		const open = state.controlsOpen;
		const hidden = (instance.__pivotExcludedCoordinates?.size ?? 0) + (instance.__pivotExcludedPaths?.length ?? 0);
		const controls = bar.createEl("button", {
			cls: `pivot-bar-button${open ? " is-active" : ""}`,
			text: open ? "Hide controls" : hidden > 0 ? `Controls (${hidden} hidden)` : "Controls",
		});
		controls.addEventListener("click", () => {
			state.controlsOpen = !open;
			rerender();
		});
		renderQuickFilterGroup(instance, bar, onToggleQuickFilter);
		if (!open) return bar;
	}
	const levelDragState: LevelDragState = { current: null };
	renderLevelGroup(instance, bar, "row", "Rows", rowProps, levelDragState, onToggleLevel, onReorderLevel);
	renderLevelGroup(instance, bar, "column", "Columns", colProps, levelDragState, onToggleLevel, onReorderLevel);

	const transposed = instance.__pivotTransposed === true;
	const transposeButton = bar.createEl("button", {
		cls: `pivot-bar-button${transposed ? " is-active" : ""}`,
		text: "Transpose",
	});
	transposeButton.setAttribute(
		"title",
		transposed ? "Swap the row and column hierarchies back" : "Swap the row and column hierarchies"
	);
	transposeButton.addEventListener("click", () => {
		swapAxes(instance);
		void instance.render?.();
	});

	const resetButton = bar.createEl("button", { cls: "pivot-bar-button", text: "Reset" });
	resetButton.setAttribute(
		"title",
		"Back to the default view: every row/column level on, transpose off, every option off, nothing hidden or collapsed. Quick filters are kept."
	);
	resetButton.addEventListener("click", () => {
		resetViewState(instance);
		void instance.render?.();
	});

	renderTextSizeGroup(instance, bar);
	// Sizes only make sense to nudge with a mouse: a phone's column width is
	// capped to the screen anyway (see renderTable), and its settings panel has
	// the sliders.
	if (!instance.__pivotTouch) {
		renderStepperGroup(instance, bar, {
			label: "COL WIDTH",
			key: "columnWidth",
			value: instance.columnWidth ?? 280,
			fallback: 280,
			min: 200,
			max: 500,
			step: 20,
			apply: (value) => (instance.columnWidth = value),
			smaller: "Narrower columns (with Fit columns, the widest a column can be)",
			larger: "Wider columns (with Fit columns, the widest a column can be)",
		});
		renderStepperGroup(instance, bar, {
			label: "ROW HEIGHT",
			key: "maxSwimlaneHeight",
			value: instance.maxSwimlaneHeight ?? 600,
			fallback: 600,
			min: 300,
			max: 1200,
			step: 50,
			apply: (value) => (instance.maxSwimlaneHeight = value),
			smaller: "Lower maximum row height (a taller row scrolls inside)",
			larger: "Higher maximum row height (a taller row scrolls inside)",
		});
	}
	renderAddTaskButton(instance, bar);
	renderFullScreenButton(instance, bar, rerender);
	renderReloadButton(instance, bar);

	renderOptionToggleGroup(instance, bar);
	// Last, because this group grows and shrinks as values are hidden — the
	// controls above it keep their positions instead of shifting around.
	renderHiddenGroup(instance, bar, onShowCoordinate, rerender);
	return bar;
}

// ---------------------------------------------------------------------------
// Text size — scales the text on cards and headers, in steps. Mostly for Fit
// columns: smaller text is narrower, so each fitted column shows more before
// it hits the Column Width ceiling (and larger text is there for reading).
// Saved with the view (the "textScale" option, a percentage).
// ---------------------------------------------------------------------------

export const TEXT_SCALE_MIN = 60;
export const TEXT_SCALE_MAX = 160;
const TEXT_SCALE_STEP = 10;

/** A saved text size as a whole percentage within range; 100 for anything unusable. */
export function clampTextScale(raw: unknown): number {
	const value = typeof raw === "number" ? raw : Number(raw);
	if (!Number.isFinite(value) || value <= 0) return 100;
	return Math.min(TEXT_SCALE_MAX, Math.max(TEXT_SCALE_MIN, Math.round(value)));
}

/** "A−  100%  A+": click the percentage to go back to 100%. */
function renderTextSizeGroup(instance: KanbanViewInstance, bar: HTMLElement): void {
	const scale = clampTextScale(instance.__pivotTextScale);
	const group = bar.createDiv({ cls: "pivot-level-group" });
	group.createSpan({ cls: "pivot-level-group__label", text: "TEXT" });
	const change = (next: number) => {
		instance.__pivotTextScale = clampTextScale(next);
		instance.config?.set("textScale", instance.__pivotTextScale);
		void instance.render?.();
	};
	const smaller = group.createEl("button", { cls: "pivot-bar-button pivot-text-size__button", text: "A−" });
	smaller.setAttribute("title", "Smaller text (fits more in each column)");
	smaller.disabled = scale <= TEXT_SCALE_MIN;
	smaller.addEventListener("click", () => change(scale - TEXT_SCALE_STEP));
	const readout = group.createEl("button", {
		cls: `pivot-bar-button pivot-text-size__readout${scale === 100 ? "" : " is-active"}`,
		text: `${scale}%`,
	});
	readout.setAttribute("title", scale === 100 ? "Text size" : "Back to 100%");
	readout.addEventListener("click", () => {
		if (scale !== 100) change(100);
	});
	const larger = group.createEl("button", { cls: "pivot-bar-button pivot-text-size__button", text: "A+" });
	larger.setAttribute("title", "Larger text");
	larger.disabled = scale >= TEXT_SCALE_MAX;
	larger.addEventListener("click", () => change(scale + TEXT_SCALE_STEP));
}

/**
 * A "−  280px  +" control for a numeric view option, in the same style as the
 * text size's: it writes straight to the option the view-settings slider of
 * the same name edits, so the two always agree. Click the value to go back to
 * the default. Steps stay within the slider's range.
 */
function renderStepperGroup(
	instance: KanbanViewInstance,
	bar: HTMLElement,
	spec: {
		label: string;
		key: string;
		value: number;
		fallback: number;
		min: number;
		max: number;
		step: number;
		apply: (value: number) => void;
		smaller: string;
		larger: string;
	}
): void {
	const group = bar.createDiv({ cls: "pivot-level-group" });
	group.createSpan({ cls: "pivot-level-group__label", text: spec.label });
	const change = (next: number) => {
		const value = Math.min(spec.max, Math.max(spec.min, next));
		spec.apply(value);
		instance.config?.set(spec.key, value);
		void instance.render?.();
	};
	const smaller = group.createEl("button", { cls: "pivot-bar-button pivot-text-size__button", text: "−" });
	smaller.setAttribute("title", spec.smaller);
	smaller.disabled = spec.value <= spec.min;
	smaller.addEventListener("click", () => change(spec.value - spec.step));
	const readout = group.createEl("button", {
		cls: `pivot-bar-button pivot-text-size__readout${spec.value === spec.fallback ? "" : " is-active"}`,
		text: `${spec.value}px`,
	});
	readout.setAttribute("title", spec.value === spec.fallback ? "Default" : `Back to ${spec.fallback}px`);
	readout.addEventListener("click", () => {
		if (spec.value !== spec.fallback) change(spec.fallback);
	});
	const larger = group.createEl("button", { cls: "pivot-bar-button pivot-text-size__button", text: "+" });
	larger.setAttribute("title", spec.larger);
	larger.disabled = spec.value >= spec.max;
	larger.addEventListener("click", () => change(spec.value + spec.step));
}

/**
 * "+ Task": opens TaskNotes' own new-task dialog (the one its "Create new
 * task" command shows), so a task can be added without leaving the board.
 * The board refreshes by itself when the new note is indexed.
 */
function renderAddTaskButton(instance: KanbanViewInstance, bar: HTMLElement): void {
	const button = bar.createEl("button", { cls: "pivot-bar-button pivot-add-task", text: "+ Task" });
	button.setAttribute("title", "Add a new task");
	button.addEventListener("click", () => {
		if (instance.plugin.openTaskCreationModal) {
			instance.plugin.openTaskCreationModal();
			return;
		}
		(instance.plugin.app as unknown as {
			commands?: { executeCommandById?(id: string): boolean };
		}).commands?.executeCommandById?.("tasknotes:create-new-task");
	});
}

// ---------------------------------------------------------------------------
// Full screen — the board fills the window and nothing of Obsidian's own
// interface (sidebars, tabs, title bars) shows around it. Two layers: the board
// is pinned over the whole window by CSS, which works everywhere, and on
// desktop the window itself is also put into full screen so the title bar and
// taskbar go too. The state lives on the controller, so changing an option
// (which rebuilds the view) doesn't drop out of it. Esc leaves.
// ---------------------------------------------------------------------------

let stopWatchingFullScreen: (() => void) | null = null;

/** Turns full screen on or off for this board, then redraws it. */
function setFullScreen(instance: KanbanViewInstance, on: boolean, rerender: () => void): void {
	const state = boardState(instance);
	const doc = activeDocument;
	state.fullScreen = on;
	if (on) {
		if (!Platform.isMobile && !doc.fullscreenElement) {
			state.realFullScreen = true;
			// Refused (or unsupported)? The board still fills the window.
			doc.documentElement.requestFullscreen().catch(() => {
				state.realFullScreen = false;
			});
		}
	} else {
		const undo = state.realFullScreen;
		state.realFullScreen = false;
		if (undo && doc.fullscreenElement) void doc.exitFullscreen().catch(() => {});
		stopWatchingFullScreen?.();
	}
	rerender();
}

/**
 * While full screen is on: Esc leaves it (unless a dialog or menu is open —
 * Esc belongs to that), and so does leaving the window's own full screen by
 * other means. One watcher at a time; each render re-points it at the live
 * board, since a rebuild replaces the instance.
 */
function watchFullScreen(instance: KanbanViewInstance, container: HTMLElement, rerender: () => void): void {
	stopWatchingFullScreen?.();
	const doc = container.ownerDocument;
	const state = boardState(instance);
	const stop = () => {
		doc.removeEventListener("keydown", onKey, true);
		doc.removeEventListener("fullscreenchange", onChange);
		if (stopWatchingFullScreen === stop) stopWatchingFullScreen = null;
	};
	const leave = () => {
		stop();
		if (container.isConnected) setFullScreen(instance, false, rerender);
		else state.fullScreen = false;
	};
	function onKey(event: KeyboardEvent): void {
		if (event.key !== "Escape") return;
		if (!container.isConnected) return leave();
		if (doc.querySelector(".modal-container, .menu, .suggestion-container")) return;
		event.preventDefault();
		event.stopPropagation();
		leave();
	}
	function onChange(): void {
		if (!doc.fullscreenElement && state.realFullScreen) leave();
	}
	doc.addEventListener("keydown", onKey, true);
	doc.addEventListener("fullscreenchange", onChange);
	stopWatchingFullScreen = stop;
}

function renderFullScreenButton(instance: KanbanViewInstance, bar: HTMLElement, rerender: () => void): void {
	const on = boardState(instance).fullScreen;
	const button = bar.createEl("button", {
		cls: `pivot-bar-button${on ? " is-active" : ""}`,
		text: on ? "Exit full screen" : "Full screen",
	});
	button.setAttribute("title", on ? "Back to the normal layout (Esc)" : "Fill the whole window with the board");
	button.addEventListener("click", () => setFullScreen(instance, !on, rerender));
}

/**
 * "Reload": reloads the whole Obsidian window — the same as Ctrl+R — so a
 * plugin update takes effect. Switching the plugin off and on isn't enough:
 * Bases has no way to unregister a view, so the board would keep running the
 * code it was registered with. Obsidian restores the open tabs afterwards.
 */
function renderReloadButton(instance: KanbanViewInstance, bar: HTMLElement): void {
	const button = bar.createEl("button", { cls: "pivot-bar-button", text: "Reload" });
	button.setAttribute("title", "Reload Obsidian (like Ctrl+R) so a plugin update takes effect");
	button.addEventListener("click", () => {
		const commands = (instance.plugin.app as unknown as {
			commands?: { commands?: Record<string, unknown>; executeCommandById?(id: string): boolean };
		}).commands;
		if (commands?.commands?.["app:reload"] !== undefined && commands.executeCommandById) {
			commands.executeCommandById("app:reload");
		} else {
			window.location.reload();
		}
	});
}

/**
 * The standing list of what's hidden, each clickable to put that one back:
 * values hidden everywhere, then coordinates hidden in one place only (read
 * as their full path, "status: Project › action: Work").
 */
function renderHiddenGroup(
	instance: KanbanViewInstance,
	bar: HTMLElement,
	onShowCoordinate: (key: string) => void,
	rerender: () => void
): void {
	const hidden = [...(instance.__pivotExcludedCoordinates ?? [])];
	const hiddenPaths = instance.__pivotExcludedPaths ?? [];
	if (hidden.length === 0 && hiddenPaths.length === 0) return;
	const group = bar.createDiv({ cls: "pivot-level-group" });
	group.createSpan({ cls: "pivot-level-group__label", text: "HIDDEN" });
	// "None" renders blank as a header label, which would leave a chip reading
	// "action:" with nothing after it — fall back to the raw value.
	const segmentText = (propertyId: string, value: string) =>
		`${propertyId}: ${displayLabel(instance, propertyId, value) || value}`;
	for (const key of hidden) {
		const parsed = splitCoordinateKey(key);
		if (!parsed) continue;
		const chip = group.createEl("button", {
			cls: "pivot-hidden-chip",
			text: `${segmentText(parsed.propertyId, parsed.value)} ✕`,
		});
		chip.setAttribute("title", "Hidden everywhere — click to show this value again");
		chip.addEventListener("click", () => onShowCoordinate(key));
	}
	for (const path of hiddenPaths) {
		const chip = group.createEl("button", {
			cls: "pivot-hidden-chip",
			text: `${path.map((segment) => segmentText(segment.propertyId, segment.value)).join(" › ")} ✕`,
		});
		chip.setAttribute("title", "Hidden here only — click to show it again");
		chip.addEventListener("click", () => {
			setExcludedPaths(instance, hiddenPaths.filter((entry) => entry !== path));
			rerender();
		});
	}
}

function compareValues(
	instance: KanbanViewInstance,
	axis: "row" | "column",
	propertyId: string,
	a: string,
	b: string,
	parentValue: string | undefined
): number {
	if (a === "None") return 1;
	if (b === "None") return -1;

	const clean = stripPropertyPrefix(propertyId);

	// Manually drag-reordered wins over any automatic ordering. Values not
	// in the saved order (new since the last drag) sort after known ones,
	// in their own alphabetical order.
	const orderMap = axis === "row" ? instance.__pivotRowOrder : instance.__pivotColumnOrder;
	const savedOrder = orderMap?.[clean];
	if (savedOrder && savedOrder.length > 0) {
		const indexA = savedOrder.indexOf(a);
		const indexB = savedOrder.indexOf(b);
		if (indexA !== -1 || indexB !== -1) {
			if (indexA === -1) return 1;
			if (indexB === -1) return -1;
			return indexA - indexB;
		}
	}

	// Declared enumerations are written in a deliberate order (a workflow
	// order, typically, not an alphabetical one), so honour it — below a
	// manual drag, which is a more specific instruction, but above the
	// generic fallbacks.
	const declared = configuredEnumValues(instance, clean, parentValue);
	if (declared.length > 0) {
		const indexOf = (value: string) => declared.findIndex((entry) => entry.toLowerCase() === value.toLowerCase());
		const indexA = indexOf(a);
		const indexB = indexOf(b);
		if (indexA !== -1 || indexB !== -1) {
			if (indexA === -1) return 1;
			if (indexB === -1) return -1;
			return indexA - indexB;
		}
	}

	const statusField = instance.plugin.fieldMapper?.toUserField?.("status");
	const priorityField = instance.plugin.fieldMapper?.toUserField?.("priority");
	if (clean === statusField && instance.plugin.statusManager) {
		const diff = instance.plugin.statusManager.getStatusOrder(a) - instance.plugin.statusManager.getStatusOrder(b);
		if (diff !== 0) return diff;
	}
	if (clean === priorityField && instance.plugin.priorityManager) {
		const diff =
			instance.plugin.priorityManager.getPriorityWeight(b) -
			instance.plugin.priorityManager.getPriorityWeight(a);
		if (diff !== 0) return diff;
	}
	return a.localeCompare(b);
}

/**
 * Status/priority are enumerations with a fixed, known value set — the
 * native Kanban board always creates a column/lane for every one of them
 * (even with zero current tasks) and only *then* applies hide-empty. Our
 * buckets otherwise only come from values actually present on a task, so an
 * enum value with no tasks right now would never become a node at all,
 * regardless of the hide-empty toggle — nothing for that toggle to show.
 * This seeds empty buckets up front so hide-empty has something to act on.
 *
 * A value the user select-to-hid excluded is deliberately skipped here: it
 * would otherwise get reseeded as an empty bucket every render, so the node
 * itself never actually disappears — only its (unseeded, non-enum) children
 * would, since those really do run out of tasks. Skipping it here lets the
 * exact same "no bucket exists" path that already removes non-enum
 * coordinates also remove the coordinate itself, taking any children with it.
 */
function seedEnumBuckets(
	instance: KanbanViewInstance,
	propertyId: string,
	buckets: Map<string, TaskInfo[]>,
	parentValue: string | undefined,
	parentPath: PathSegment[]
): void {
	const clean = stripPropertyPrefix(propertyId);
	const statusField = instance.plugin.fieldMapper?.toUserField?.("status");
	const priorityField = instance.plugin.fieldMapper?.toUserField?.("priority");

	const seed = (value: string) => {
		if (isCoordinateExcluded(instance, propertyId, value)) return;
		if (isPathExcluded(instance, [...parentPath, { propertyId, value }])) return;
		if (hasBucket(buckets, value)) return;
		buckets.set(value, []);
	};

	if (clean === statusField) {
		for (const status of instance.plugin.statusManager?.getAllStatuses() ?? []) seed(status.value);
	} else if (clean === priorityField) {
		for (const priority of instance.plugin.priorityManager?.getAllPriorities() ?? []) seed(priority.value);
	}
	for (const value of configuredEnumValues(instance, clean, parentValue)) seed(value);
}

/**
 * Case-insensitive, because a declared value ("Project") and the frontmatter
 * it's meant to describe ("project") otherwise seed two separate buckets for
 * the same thing. Real values are bucketed first, so they always win.
 */
function hasBucket(buckets: Map<string, TaskInfo[]>, value: string): boolean {
	if (buckets.has(value)) return true;
	const lower = value.toLowerCase();
	for (const key of buckets.keys()) {
		if (key.toLowerCase() === lower) return true;
	}
	return false;
}

/** Declared values for a property, narrowed to those valid under `parentValue` when the spec restricts by parent. */
function configuredEnumValues(
	instance: KanbanViewInstance,
	cleanPropertyId: string,
	parentValue: string | undefined
): string[] {
	const entry = instance.__pivotEnumerations?.[cleanPropertyId];
	if (!entry) return [];
	if (Array.isArray(entry)) return entry;
	// Restricted by parent. At the outermost level there's no parent to match,
	// so the "" entry answers instead (it can't collide with a real parent
	// value — a missing one buckets as "None", never ""). After a level is
	// toggled off, the parent can also be a value of some other property; that
	// declares nothing here, which is the right answer.
	if (parentValue === undefined) return entry[""] ?? [];
	const lower = parentValue.toLowerCase();
	const match = Object.keys(entry).find((key) => key.toLowerCase() === lower);
	return match === undefined ? [] : entry[match];
}

function buildAxisTree(
	instance: KanbanViewInstance,
	axis: "row" | "column",
	tasks: TaskInfo[],
	properties: readonly string[],
	depth: number,
	parentValue?: string,
	parentPath: PathSegment[] = []
): PivotAxisNode[] {
	if (depth >= properties.length) return [];
	const propertyId = properties[depth];
	const buckets = new Map<string, TaskInfo[]>();

	for (const task of tasks) {
		for (const value of readPropertyValues(instance, task, propertyId)) {
			let bucket = buckets.get(value);
			if (!bucket) {
				bucket = [];
				buckets.set(value, bucket);
			}
			bucket.push(task);
		}
	}

	// After the real values, not before: a declared value that differs only in
	// case from one already in the data should fold into it rather than open a
	// second, permanently empty bucket beside it.
	seedEnumBuckets(instance, propertyId, buckets, parentValue, parentPath);

	const isLastLevel = depth === properties.length - 1;
	let nodes: PivotAxisNode[] = Array.from(buckets.entries()).map(([value, bucketTasks]) => {
		// seedEnumBuckets can leave a status/priority bucket with zero tasks
		// at a non-last level; recursing into it here would otherwise produce
		// children: [] (an empty array) rather than null. Downstream code
		// (assignColumnLayout, flattenRows) only checks `!node.children` to
		// detect a leaf, and `![]` is false in JS, so an empty-array node
		// would be wrongly treated as "has children" — assignColumnLayout
		// then crashes doing children[0].startCol on that empty array,
		// which silently aborts the whole render. Normalize to null.
		const childNodes = isLastLevel
			? null
			: buildAxisTree(instance, axis, bucketTasks, properties, depth + 1, value, [...parentPath, { propertyId, value }]);
		return {
			propertyId,
			value,
			tasks: bucketTasks,
			count: bucketTasks.length,
			children: childNodes && childNodes.length > 0 ? childNodes : null,
		};
	});

	// "Mask None" drops the *tasks* that have no value at some level, which
	// leaves an empty husk behind: a node whose whole contents were masked
	// ends up with no tasks and, since nothing below it survived either, no
	// children — while a genuinely declared drop target always reaches the
	// deepest level. So a childless node above the last level is exactly one
	// that could only ever have held masked tasks, and goes too. This
	// cascades on the way back up: a parent left with no surviving children
	// becomes childless at its own level and is dropped by the same rule.
	// Hide-empty would also clear these, but it would take the
	// declared-but-empty drop targets with it, which is the opposite of why
	// they were declared.
	if (instance.__pivotHideNoneCoordinates === true) {
		nodes = nodes.filter((node) => node.value !== "None" && (isLastLevel || node.children !== null));
	} else if (instance.__pivotHideNoneOuterCoordinates === true && depth === 0) {
		// "Mask None (L1)" only ever masks the outermost level, so no husks
		// form below it — just a "None" here to drop, and only if a
		// declared enumeration seeded one (its tasks are already gone).
		nodes = nodes.filter((node) => node.value !== "None");
	}

	nodes.sort((a, b) => compareValues(instance, axis, propertyId, a.value, b.value, parentValue));
	return nodes;
}

/** Drops nodes with zero tasks, unless pinned; drops a parent left with no children. */
function filterEmpty(
	nodes: PivotAxisNode[],
	hideEmpty: boolean,
	pinned: readonly string[]
): PivotAxisNode[] {
	if (!hideEmpty) return nodes;
	const result: PivotAxisNode[] = [];
	for (const node of nodes) {
		const isPinned = pinned.includes(node.value);
		if (node.children) {
			const filteredChildren = filterEmpty(node.children, hideEmpty, pinned);
			if (filteredChildren.length > 0 || node.count > 0 || isPinned) {
				result.push({ ...node, children: filteredChildren });
			}
		} else if (node.count > 0 || isPinned) {
			result.push(node);
		}
	}
	return result;
}

/**
 * The configured row/column property list, minus any levels toggled off via
 * the level-toggle bar. Disabling a level doesn't just hide it — it's
 * removed from the hierarchy entirely, so remaining levels collapse up
 * (e.g. disabling level 2 of 3 makes level 3 the new level 2).
 */
export function getEffectiveAxisProperties(instance: KanbanViewInstance, axis: "row" | "column"): string[] {
	const all = axis === "row" ? (instance.__pivotRows ?? []) : (instance.__pivotColumns ?? []);
	const disabled = axis === "row" ? instance.__pivotDisabledRowLevels : instance.__pivotDisabledColumnLevels;
	if (!disabled || disabled.size === 0) return all;
	return all.filter((propertyId) => !disabled.has(stripPropertyPrefix(propertyId)));
}

// ---------------------------------------------------------------------------
// Select-to-hide — double-clicking a row/column header toggles its value
// (clean property id + value) into the hidden-everywhere set; a single click
// on a nested header hides just that coordinate in its parents' context (a
// hidden path). Either way the matching tasks are filtered out of the task
// list *before* the row/column trees are built, so the node — and any
// children under it — doesn't just look empty, it's structurally gone and the
// grid reclaims that space, the same as a naturally-empty bucket would be
// with hide-empty on. Both are persisted, listed back as HIDDEN chips, and
// cleared in bulk by Reset.
// ---------------------------------------------------------------------------

function coordinateKey(propertyId: string, value: string): string {
	return `${stripPropertyPrefix(propertyId)}|${value}`;
}

/**
 * Case-insensitive, like bucketing (see hasBucket): a value hidden as it
 * appears in the data ("task") must also stop a declared enumeration value
 * ("Task") from seeding the same coordinate straight back as an empty one.
 */
function isCoordinateExcluded(instance: KanbanViewInstance, propertyId: string, value: string): boolean {
	const excluded = instance.__pivotExcludedCoordinates;
	if (!excluded || excluded.size === 0) return false;
	const key = coordinateKey(propertyId, value).toLowerCase();
	for (const entry of excluded) if (entry.toLowerCase() === key) return true;
	return false;
}

type HiddenPath = { propertyId: string; value: string }[];

/** A path with clean property ids, as hidden paths are stored. */
function cleanPath(path: PathSegment[]): HiddenPath {
	return path.map((segment) => ({ propertyId: stripPropertyPrefix(segment.propertyId), value: segment.value }));
}

function samePath(a: HiddenPath, b: HiddenPath): boolean {
	return (
		a.length === b.length &&
		a.every(
			(segment, i) =>
				segment.propertyId === b[i].propertyId && segment.value.toLowerCase() === b[i].value.toLowerCase()
		)
	);
}

/** Whether the coordinate at `path` (hidden here, not everywhere) is hidden — so seeding mustn't bring it back. */
function isPathExcluded(instance: KanbanViewInstance, path: PathSegment[]): boolean {
	const hidden = instance.__pivotExcludedPaths;
	if (!hidden || hidden.length === 0) return false;
	const clean = cleanPath(path);
	return hidden.some((entry) => samePath(entry, clean));
}

function toggleExcludedPath(instance: KanbanViewInstance, path: PathSegment[]): void {
	const clean = cleanPath(path);
	const current = instance.__pivotExcludedPaths ?? [];
	const without = current.filter((entry) => !samePath(entry, clean));
	setExcludedPaths(instance, without.length === current.length ? [...current, clean] : without);
}

function setExcludedPaths(instance: KanbanViewInstance, paths: HiddenPath[]): void {
	instance.__pivotExcludedPaths = paths;
	instance.config?.set(
		"hiddenPaths",
		JSON.stringify(paths.map((path) => path.map((segment) => [segment.propertyId, segment.value])))
	);
}

/** Whether `task` sits at `path`: it carries every segment's value. */
function taskAtPath(instance: KanbanViewInstance, task: TaskInfo, path: HiddenPath): boolean {
	return path.every((segment) => {
		const target = segment.value.toLowerCase();
		return readPropertyValues(instance, task, segment.propertyId).some((value) => value.toLowerCase() === target);
	});
}

/**
 * What hiding a header does: `everywhere` hides its value wherever it appears
 * (a double click), `here` hides just this coordinate in its parents' context
 * (a single click) — null for an outermost header, where the two are the same.
 * Both collapse it too, so it doesn't come back expanded once shown again.
 */
function hideActions(
	instance: KanbanViewInstance,
	collapseKey: string,
	path: PathSegment[],
	rerender: () => void
): { everywhere: () => void; here: (() => void) | null } {
	const last = path[path.length - 1];
	return {
		everywhere: () => {
			toggleCollapsed(instance, collapseKey);
			toggleExcludedCoordinate(instance, last.propertyId, last.value);
			rerender();
		},
		here:
			path.length > 1
				? () => {
						toggleCollapsed(instance, collapseKey);
						toggleExcludedPath(instance, path);
						rerender();
					}
				: null,
	};
}

function toggleExcludedCoordinate(instance: KanbanViewInstance, propertyId: string, value: string): void {
	const set = new Set(instance.__pivotExcludedCoordinates ?? []);
	const key = coordinateKey(propertyId, value);
	if (set.has(key)) set.delete(key);
	else set.add(key);
	setExcludedCoordinates(instance, set);
}

function setExcludedCoordinates(instance: KanbanViewInstance, set: Set<string>): void {
	instance.__pivotExcludedCoordinates = set;
	instance.config?.set("hiddenCoordinates", JSON.stringify([...set]));
}

/** Splits on the *first* separator only — a value can itself contain "|" (e.g. "Reference | Checklist"). */
function splitCoordinateKey(key: string): { propertyId: string; value: string } | null {
	const index = key.indexOf("|");
	if (index === -1) return null;
	return { propertyId: key.slice(0, index), value: key.slice(index + 1) };
}

function excludeSelectedCoordinates(instance: KanbanViewInstance, tasks: TaskInfo[]): TaskInfo[] {
	const excluded = instance.__pivotExcludedCoordinates;
	// "Mask None" is just a standing exclusion of the "None" bucket on every
	// level, so it rides along here rather than filtering in its own pass.
	// "Mask None (L1)" is the same exclusion on the outermost effective level
	// of each axis only; plain "Mask None" already covers it when both are on.
	const hideNone = instance.__pivotHideNoneCoordinates === true;
	const hideOuterNone = !hideNone && instance.__pivotHideNoneOuterCoordinates === true;
	const hiddenPaths = instance.__pivotExcludedPaths ?? [];
	if (!hideNone && !hideOuterNone && (!excluded || excluded.size === 0) && hiddenPaths.length === 0) return tasks;
	const rowProps = getEffectiveAxisProperties(instance, "row");
	const colProps = getEffectiveAxisProperties(instance, "column");
	const properties = [...new Set([...rowProps, ...colProps])];
	const outerProperties = new Set(hideOuterNone ? [rowProps[0], colProps[0]].filter((p) => p !== undefined) : []);
	// Case-insensitive, the same as isCoordinateExcluded.
	const excludedLower = new Set([...(excluded ?? [])].map((key) => key.toLowerCase()));
	return tasks.filter(
		(task) =>
			properties.every((propertyId) => {
				const values = readPropertyValues(instance, task, propertyId);
				if ((hideNone || outerProperties.has(propertyId)) && values.includes("None")) return false;
				return !values.some((value) => excludedLower.has(coordinateKey(propertyId, value).toLowerCase()));
			}) && !hiddenPaths.some((path) => taskAtPath(instance, task, path))
	);
}

export function buildRowTree(instance: KanbanViewInstance, tasks: TaskInfo[]): PivotAxisNode[] {
	const tree = buildAxisTree(instance, "row", tasks, getEffectiveAxisProperties(instance, "row"), 0);
	return filterEmpty(tree, instance.hideEmptySwimLanes === true, []);
}

export function buildColumnTree(instance: KanbanViewInstance, tasks: TaskInfo[]): PivotAxisNode[] {
	const tree = buildAxisTree(instance, "column", tasks, getEffectiveAxisProperties(instance, "column"), 0);
	return filterEmpty(tree, instance.hideEmptyColumns === true, instance.pinnedColumns ?? []);
}

// ---------------------------------------------------------------------------
// Collapse state
// ---------------------------------------------------------------------------

function pathKey(path: PathSegment[]): string {
	return path.map((s) => `${s.propertyId}=${s.value}`).join("/");
}

function isCollapsed(instance: KanbanViewInstance, key: string): boolean {
	return instance.__pivotCollapsedPaths?.has(key) ?? false;
}

function toggleCollapsed(instance: KanbanViewInstance, key: string): boolean {
	if (!instance.__pivotCollapsedPaths) instance.__pivotCollapsedPaths = new Set();
	const set = instance.__pivotCollapsedPaths;
	if (set.has(key)) {
		set.delete(key);
		return false;
	}
	set.add(key);
	return true;
}

// ---------------------------------------------------------------------------
// Column layout: assign each leaf a sequential index and each node its span
// ---------------------------------------------------------------------------

interface ColumnLayoutNode extends PivotAxisNode {
	path: PathSegment[];
	startCol: number; // 0-based, among leaf columns only
	span: number;
	children: ColumnLayoutNode[] | null;
	collapsedHere: boolean;
}

function assignColumnLayout(
	instance: KanbanViewInstance,
	nodes: PivotAxisNode[],
	parentPath: PathSegment[],
	counter: { value: number }
): ColumnLayoutNode[] {
	return nodes.map((node) => {
		const path = [...parentPath, { propertyId: node.propertyId, value: node.value }];
		const collapsedHere = isCollapsed(instance, `C:${pathKey(path)}`);
		if (!node.children || collapsedHere) {
			const startCol = counter.value;
			counter.value += 1;
			return { ...node, path, children: null, startCol, span: 1, collapsedHere };
		}
		const children = assignColumnLayout(instance, node.children, path, counter);
		const span = children.reduce((sum, c) => sum + c.span, 0);
		return { ...node, path, children, startCol: children[0].startCol, span, collapsedHere: false };
	});
}

function collectHeaderRows(nodes: ColumnLayoutNode[], depth: number, out: ColumnLayoutNode[][]): void {
	if (!out[depth]) out[depth] = [];
	for (const node of nodes) {
		out[depth].push(node);
		if (node.children) collectHeaderRows(node.children, depth + 1, out);
	}
}

function collectLeafColumns(nodes: ColumnLayoutNode[]): ColumnLayoutNode[] {
	const leaves: ColumnLayoutNode[] = [];
	for (const node of nodes) {
		if (node.children) leaves.push(...collectLeafColumns(node.children));
		else leaves.push(node);
	}
	return leaves;
}

// ---------------------------------------------------------------------------
// Folding — everything left of an anchored column header (or above an
// anchored row label) drawn as one narrow strip instead, for getting the
// start of a wide or long board out of the way without hiding any tasks.
// ---------------------------------------------------------------------------

/** Width of the strip folded columns leave behind. */
const FOLD_STRIP_PX = 22;

/** The header at `key` (a pathKey), at any level, or null. */
function findColumnNode(nodes: ColumnLayoutNode[], key: string): ColumnLayoutNode | null {
	if (!key) return null;
	for (const node of nodes) {
		if (pathKey(node.path) === key) return node;
		const found = node.children ? findColumnNode(node.children, key) : null;
		if (found) return found;
	}
	return null;
}

/** Whether `ancestor` is a strict prefix of `path` — a group the path's row sits in. */
function isPathPrefix(ancestor: PathSegment[], path: PathSegment[]): boolean {
	return (
		ancestor.length < path.length &&
		ancestor.every((segment, i) => segment.propertyId === path[i].propertyId && segment.value === path[i].value)
	);
}

/**
 * Drops every row that comes before the fold anchor in the board-wide order
 * from `entries`, in place — whether or not this table has the anchor row
 * itself — except the groups the anchor sits in, whose labels would otherwise
 * leave it out of context, and any group with a row still under it. Returns
 * how many rows went.
 */
function foldRowsAbove(entries: RowLayoutEntry[], fold: FoldContext | undefined): number {
	if (!fold || fold.rowAnchorIndex <= 0) return 0;
	const keep = entries.map((entry) => {
		const index = fold.rowOrder.get(pathKey(entry.path));
		return index === undefined || index >= fold.rowAnchorIndex || isPathPrefix(entry.path, fold.rowAnchorPath);
	});
	for (let i = entries.length - 1; i >= 0; i--) {
		if (keep[i]) continue;
		for (let j = i + 1; j < entries.length && entries[j].depth > entries[i].depth; j++) {
			if (keep[j]) {
				keep[i] = true;
				break;
			}
		}
	}
	const kept = entries.filter((_, i) => keep[i]);
	const folded = entries.length - kept.length;
	entries.splice(0, entries.length, ...kept);
	return folded;
}

/**
 * The folds for this render, over the whole board (see FoldContext): the row
 * fold's place in the board-wide row order, and which tasks the unfolded rows
 * and columns hold, so the axis built from them — and hide-empty, Mask None,
 * the counts — covers only what's left showing. Folds only along an index
 * that's drawn, the same as renderTable: Compact cols hides the row index,
 * Compact rows the column headers.
 */
function computeFolds(instance: KanbanViewInstance, tasks: TaskInfo[], hasColumns: boolean): FoldContext {
	const compactColumns = instance.__pivotCompactColumnCells === true && hasColumns;
	const compactRows = !compactColumns && instance.__pivotCompactRowCells === true && hasColumns;
	const rowEntries: RowLayoutEntry[] = [];
	if (getEffectiveAxisProperties(instance, "row").length > 0) {
		flattenRows(instance, buildRowTree(instance, tasks), [], 0, rowEntries);
	}
	const rowOrder = new Map(rowEntries.map((entry, index) => [pathKey(entry.path), index]));
	const anchorKey = compactColumns ? "" : (instance.__pivotFoldRowsBefore ?? "");
	const rowAnchorIndex = anchorKey ? (rowOrder.get(anchorKey) ?? -1) : -1;
	const fold: FoldContext = {
		rowOrder,
		rowAnchorIndex,
		rowAnchorPath: rowAnchorIndex >= 0 ? rowEntries[rowAnchorIndex].path : [],
		rowTasks: null,
		columnTasks: null,
		columnOrder: new Map(),
		columnAnchorStart: 0,
	};
	if (rowAnchorIndex > 0) {
		const shown = [...rowEntries];
		foldRowsAbove(shown, fold);
		fold.rowTasks = new Set(shown.filter((entry) => entry.isLeaf).flatMap((entry) => entry.node.tasks));
	}
	const columnKey = compactRows || !hasColumns ? "" : (instance.__pivotFoldColumnsBefore ?? "");
	if (columnKey) {
		// Positions from every task, not just the unfolded rows', so a column
		// fold holds even where a row fold has emptied its anchor column.
		const layout = assignColumnLayout(instance, buildColumnTree(instance, tasks), [], { value: 0 });
		const record = (nodes: ColumnLayoutNode[]) => {
			for (const node of nodes) {
				fold.columnOrder.set(pathKey(node.path), { start: node.startCol, end: node.startCol + node.span });
				if (node.children) record(node.children);
			}
		};
		record(layout);
		const anchor = findColumnNode(layout, columnKey);
		if (anchor && anchor.startCol > 0) {
			fold.columnAnchorStart = anchor.startCol;
			const shownLeaves = collectLeafColumns(layout).filter((leaf) => leaf.startCol >= anchor.startCol);
			const candidates = fold.rowTasks ? tasks.filter((task) => fold.rowTasks?.has(task)) : tasks;
			fold.columnTasks = new Set(
				candidates.filter((task) => shownLeaves.some((leaf) => intersectByPath([task], leaf.path, instance).length > 0))
			);
		}
	}
	return fold;
}

/**
 * `nodes` (a column subtree under `parentPath`) without the columns the
 * column fold covers, judged by board-wide position: a header wholly before
 * the fold goes, one spanning it keeps only its children after it.
 */
function dropFoldedColumns(nodes: PivotAxisNode[], parentPath: PathSegment[], fold: FoldContext): PivotAxisNode[] {
	if (fold.columnAnchorStart <= 0) return nodes;
	const result: PivotAxisNode[] = [];
	for (const node of nodes) {
		const path = [...parentPath, { propertyId: node.propertyId, value: node.value }];
		const position = fold.columnOrder.get(pathKey(path));
		if (position && position.end <= fold.columnAnchorStart) continue;
		if (position && position.start < fold.columnAnchorStart && node.children) {
			const children = dropFoldedColumns(node.children, path, fold);
			result.push({ ...node, children: children.length > 0 ? children : null });
		} else {
			result.push(node);
		}
	}
	return result;
}

/** `tasks` narrowed to those in the unfolded columns, if columns are folded. */
function inShownColumns(instance: KanbanViewInstance, tasks: TaskInfo[]): TaskInfo[] {
	const shown = instance.__pivotFold?.columnTasks;
	return shown ? tasks.filter((task) => shown.has(task)) : tasks;
}

/** The strip folded columns (or rows) leave behind; clicking it unfolds them. */
function renderFoldStrip(host: HTMLElement, axis: "row" | "column", title: string, onUnfold: () => void): HTMLElement {
	const strip = host.createDiv({ cls: `pivot-fold-strip pivot-fold-strip--${axis}` });
	strip.setAttribute("title", title);
	setIcon(strip.createSpan({ cls: "pivot-fold-strip__icon" }), axis === "column" ? "chevron-right" : "chevron-down");
	if (axis === "row") strip.createSpan({ cls: "pivot-fold-strip__text", text: title });
	strip.addEventListener("click", onUnfold);
	return strip;
}

// ---------------------------------------------------------------------------
// Row layout: flatten to a DFS list, each entry knows its depth + leaf-ness
// ---------------------------------------------------------------------------

interface RowLayoutEntry {
	node: PivotAxisNode;
	path: PathSegment[];
	depth: number;
	isLeaf: boolean; // false = a group heading row with no cells
	collapsedHere: boolean;
}

function flattenRows(
	instance: KanbanViewInstance,
	nodes: PivotAxisNode[],
	parentPath: PathSegment[],
	depth: number,
	out: RowLayoutEntry[]
): void {
	for (const node of nodes) {
		const path = [...parentPath, { propertyId: node.propertyId, value: node.value }];
		const collapsedHere = isCollapsed(instance, `R:${pathKey(path)}`);
		const isLeaf = !node.children || collapsedHere;
		out.push({ node, path, depth, isLeaf, collapsedHere });
		if (node.children && !collapsedHere) {
			flattenRows(instance, node.children, path, depth + 1, out);
		}
	}
}

// ---------------------------------------------------------------------------
// Rendering
// ---------------------------------------------------------------------------

function displayLabel(instance: KanbanViewInstance, propertyId: string, value: string): string {
	// "None" is our internal name for "this task has no value here" — it stays
	// the bucket key (sorting, exclusions, drop write-back all match on it),
	// but reads as visual noise in a header, so it renders blank.
	if (value === "None") return "";
	const clean = stripPropertyPrefix(propertyId);
	const statusField = instance.plugin.fieldMapper?.toUserField?.("status");
	const priorityField = instance.plugin.fieldMapper?.toUserField?.("priority");
	if (clean === statusField) {
		const config = instance.plugin.statusManager?.getStatusConfig(value);
		if (config) return config.label;
	}
	if (clean === priorityField) {
		const config = instance.plugin.priorityManager?.getPriorityConfig(value);
		if (config) return config.label;
	}
	return value;
}

function nodeColor(instance: KanbanViewInstance, propertyId: string, value: string): string | null {
	const clean = stripPropertyPrefix(propertyId);
	const statusField = instance.plugin.fieldMapper?.toUserField?.("status");
	const priorityField = instance.plugin.fieldMapper?.toUserField?.("priority");
	if (clean === statusField) return instance.plugin.statusManager?.getStatusConfig(value)?.color ?? null;
	if (clean === priorityField) return instance.plugin.priorityManager?.getPriorityConfig(value)?.color ?? null;
	return null;
}

/**
 * TaskNotes 5.2 tints a Kanban column and its header with the column's status
 * colour. The pivot does the same for each column, with the colour of the
 * outermost coordinate on its path that has one (status or priority).
 */
function tintByPath(instance: KanbanViewInstance, el: HTMLElement, path: PathSegment[], cls: string): void {
	for (const segment of path) {
		const color = segment?.propertyId ? nodeColor(instance, segment.propertyId, segment.value) : null;
		if (!color) continue;
		el.addClass(cls);
		el.style.setProperty("--tn-kanban-status-color", color);
		return;
	}
}

function renderTaskCard(instance: KanbanViewInstance, task: TaskInfo): HTMLElement | null {
	if (!instance.createRenderedTaskWrapper) return null;
	// The real wrapper TaskNotes builds — full ".kanban-view__card-wrapper"
	// element, unmodified — so every bit of card CSS (spacing, hover states,
	// selection styling) applies exactly as it does on the stock board.
	// TaskNotes also wires its own dragstart/dragend on it (reading
	// closest("[data-group]")/closest("[data-swimlane]"), which don't exist
	// in our tree — those just resolve to null and no-op harmlessly). We
	// layer our own dragstart/dragend on the *same* element on top; both
	// coexist fine since addEventListener doesn't replace handlers.
	const wrapper = instance.createRenderedTaskWrapper(task);
	moveBadgesIntoTitle(wrapper);
	addDoneButton(instance, wrapper, task);
	addDeleteButton(instance, wrapper, task);
	return wrapper;
}

/**
 * A check icon beside the trash icon: marks the task done at once, through
 * the same TaskNotes calls as Ctrl+click on the status dot (a recurring task
 * completes today's occurrence). Hidden on cards that are already done.
 */
function addDoneButton(instance: KanbanViewInstance, wrapper: HTMLElement, task: TaskInfo): void {
	if (!task.recurrence && task.status && instance.plugin.statusManager?.isCompletedStatus?.(task.status)) return;
	const host =
		wrapper.querySelector<HTMLElement>(".task-card__badges") ?? wrapper.querySelector<HTMLElement>(".task-card__title");
	if (!host) return;
	const button = host.createSpan({ cls: "pivot-card-action pivot-card-done clickable-icon" });
	button.setAttribute("aria-label", task.recurrence ? "Complete today's occurrence" : "Mark done");
	button.setAttribute("draggable", "false");
	setIcon(button, "check-circle-2");
	button.addEventListener("mousedown", (event) => {
		event.stopPropagation();
		event.preventDefault();
	});
	button.addEventListener("pointerdown", (event) => event.stopPropagation());
	button.addEventListener("click", (event) => {
		event.stopPropagation();
		event.preventDefault();
		markDone(instance.plugin.app, task.path).catch((error) => {
			console.error("[tasknotes-enhanced] Couldn't mark task done", error);
			new Notice("Couldn't mark that task done; see the console.");
		});
	});
}

/**
 * A trash icon at the end of the card's icons: deletes the task's note (not
 * just completing it), after a confirmation. The note goes wherever Obsidian's
 * "Deleted files" setting sends it (system or .trash), so it can be restored.
 * Shown on hover on desktop and always on touch screens; see styles.css.
 */
function addDeleteButton(instance: KanbanViewInstance, wrapper: HTMLElement, task: TaskInfo): void {
	const host =
		wrapper.querySelector<HTMLElement>(".task-card__badges") ?? wrapper.querySelector<HTMLElement>(".task-card__title");
	if (!host) return;
	const button = host.createSpan({ cls: "pivot-card-action pivot-card-delete clickable-icon" });
	button.setAttribute("aria-label", "Delete task note");
	button.setAttribute("draggable", "false");
	setIcon(button, "trash-2");
	const stop = (event: Event) => {
		event.stopPropagation();
		event.preventDefault();
	};
	button.addEventListener("mousedown", stop);
	button.addEventListener("pointerdown", (event) => event.stopPropagation());
	button.addEventListener("click", (event) => {
		stop(event);
		const app = instance.plugin.app;
		const file = app.vault.getAbstractFileByPath(task.path);
		if (!(file instanceof TFile)) return;
		new ConfirmDeleteModal(app, task.title || file.basename, async () => {
			try {
				await app.fileManager.trashFile(file);
				new Notice(`Deleted “${task.title || file.basename}”`);
			} catch (error) {
				console.error(`[tasknotes-enhanced] Couldn't delete ${file.path}`, error);
				new Notice("Couldn't delete the task note; see the console.");
			}
		}).open();
	});
}

class ConfirmDeleteModal extends Modal {
	constructor(
		app: App,
		private readonly title: string,
		private readonly onConfirm: () => void
	) {
		super(app);
	}

	onOpen(): void {
		this.setTitle("Delete task note?");
		this.contentEl.createEl("p", { text: `“${this.title}” will be moved to the trash.` });
		const buttons = this.contentEl.createDiv({ cls: "modal-button-container" });
		const confirm = buttons.createEl("button", { cls: "mod-warning", text: "Delete" });
		confirm.addEventListener("click", () => {
			this.close();
			this.onConfirm();
		});
		buttons.createEl("button", { text: "Cancel" }).addEventListener("click", () => this.close());
		this.scope.register([], "Enter", () => {
			this.close();
			this.onConfirm();
			return false;
		});
		window.setTimeout(() => confirm.focus(), 0);
	}

	onClose(): void {
		this.contentEl.empty();
	}
}

/**
 * Puts a card's icons (project folder, note, recurrence, reminder, ...) at the
 * end of its title, so they follow the last word of the title on the same line
 * and wrap with it, instead of sitting in a block of their own beside the title
 * — which on a phone TaskNotes turns into a whole extra row under it. Only the
 * title's text span is ever rewritten when a task updates (see TaskNotes'
 * updateTaskCard), so the icons survive in-place updates; the lookups TaskNotes
 * does for them (querySelector(".task-card__badges")) find them anywhere in the
 * card. The inline styling is in styles.css.
 */
function moveBadgesIntoTitle(wrapper: HTMLElement): void {
	const badges = wrapper.querySelector<HTMLElement>(".task-card__badges");
	const title = wrapper.querySelector<HTMLElement>(".task-card__title");
	if (badges && title && !title.contains(badges)) title.appendChild(badges);
}

type DraggedCard = { task: TaskInfo; rowPath: PathSegment[]; colPath: PathSegment[] };

type DragState = {
	current: DraggedCard | null;
	// Move mode (touch): a tap on a card picks it up, the next tap on anywhere
	// that takes drops puts it down there. See renderMoveToggle.
	moveMode: boolean;
	selected: DraggedCard | null;
	selectedEl: HTMLElement | null;
	statusEl: HTMLElement | null;
};

const MOVE_PROMPT = "Tap a card to move it";

/**
 * "Move", on touch screens: dragging across a two-axis grid is fiddly on a
 * phone even where the browser supports it, so taps do the same job — tap a
 * card to pick it up, then tap wherever it should go. Anything that takes a
 * dropped card takes the tap, under the same rules.
 */
function renderMoveToggle(instance: KanbanViewInstance, bar: HTMLElement, dragState: DragState, rerender: () => void): void {
	const state = boardState(instance);
	const on = state.moveMode;
	const button = bar.createEl("button", {
		cls: `pivot-bar-button${on ? " is-active" : ""}`,
		text: on ? "Done moving" : "Move",
	});
	button.addEventListener("click", () => {
		state.moveMode = !on;
		rerender();
	});
	if (on) dragState.statusEl = bar.createSpan({ cls: "pivot-move-status", text: MOVE_PROMPT });
}

function selectForMove(dragState: DragState, cardEl: HTMLElement | null, card: DraggedCard | null): void {
	dragState.selectedEl?.removeClass("pivot-card--selected");
	dragState.selected = card;
	dragState.selectedEl = cardEl;
	cardEl?.addClass("pivot-card--selected");
	dragState.statusEl?.setText(card ? `Moving “${card.task.title}” — tap where it goes` : MOVE_PROMPT);
}

export type DropHandler = (
	task: TaskInfo,
	sourceRowPath: PathSegment[],
	sourceColPath: PathSegment[],
	targetRowPath: PathSegment[],
	targetColPath: PathSegment[]
) => void;

function attachDragHandlers(
	cardEl: HTMLElement,
	task: TaskInfo,
	rowPath: PathSegment[],
	colPath: PathSegment[],
	dragState: DragState
): void {
	cardEl.setAttribute("draggable", "true");
	cardEl.addEventListener("dragstart", (event) => {
		dragState.current = { task, rowPath, colPath };
		cardEl.addClass("pivot-card--dragging");
		event.dataTransfer?.setData("text/plain", task.path);
	});
	cardEl.addEventListener("dragend", () => {
		cardEl.removeClass("pivot-card--dragging");
		dragState.current = null;
	});
	if (dragState.moveMode) {
		// In move mode a tap picks the card up instead of opening it. (With a
		// card already picked up, the tap never gets here: the cell around it
		// takes it first, as the destination — see attachDropTarget.)
		cardEl.addEventListener(
			"click",
			(event) => {
				event.preventDefault();
				event.stopImmediatePropagation();
				selectForMove(dragState, cardEl, { task, rowPath, colPath });
			},
			true
		);
	}
}

/** Where a dropped card lands, worked out from the card being dragged. */
type DropTarget = (dragged: DraggedCard) => { rowPath: PathSegment[]; colPath: PathSegment[] };

/**
 * Makes `el` accept a dragged card. Only card drags are handled — a header
 * being dragged to reorder values passes straight through — so this can sit
 * on a header alongside that header's own reorder handlers.
 */
function attachDropTarget(
	el: HTMLElement,
	target: DropTarget,
	dragState: DragState,
	onDrop: DropHandler,
	hoverClass = "pivot-cell--drag-over"
): void {
	el.addEventListener("dragover", (event) => {
		if (!dragState.current) return;
		event.preventDefault();
		event.stopPropagation();
		el.addClass(hoverClass);
	});
	el.addEventListener("dragleave", () => el.removeClass(hoverClass));
	el.addEventListener("drop", (event) => {
		el.removeClass(hoverClass);
		const dragged = dragState.current;
		if (!dragged) return;
		event.preventDefault();
		event.stopPropagation();
		const { rowPath, colPath } = target(dragged);
		onDrop(dragged.task, dragged.rowPath, dragged.colPath, rowPath, colPath);
	});
	if (dragState.moveMode) {
		// Capture phase, so with a card picked up, a tap anywhere in here —
		// on another card included — puts it down here rather than doing what
		// a tap on that spot normally does. With nothing picked up it passes
		// straight through.
		el.addEventListener(
			"click",
			(event) => {
				const selected = dragState.selected;
				if (!selected) return;
				event.preventDefault();
				event.stopImmediatePropagation();
				selectForMove(dragState, null, null);
				const { rowPath, colPath } = target(selected);
				onDrop(selected.task, selected.rowPath, selected.colPath, rowPath, colPath);
			},
			true
		);
	}
}

/**
 * Moves a dropped card along one axis only: onto `path` for that axis, keeping
 * its own coordinates on the other. Used for headers, and for every drop on a
 * compacted board, where the axis whose index is hidden is never rewritten.
 */
function alongAxis(axis: "row" | "column", path: PathSegment[]): DropTarget {
	return (dragged) =>
		axis === "column" ? { rowPath: dragged.rowPath, colPath: path } : { rowPath: path, colPath: dragged.colPath };
}

/**
 * Headers take cards too, moving them along the header's own axis. That's the
 * one way into a compacted column (or row) that has no empty stretch left,
 * and it reads the same everywhere else.
 */
function attachHeaderDropTarget(
	el: HTMLElement,
	axis: "row" | "column",
	path: PathSegment[],
	dragState: DragState,
	onDrop: DropHandler
): void {
	attachDropTarget(el, alongAxis(axis, path), dragState, onDrop, "pivot-node__header--drag-over");
}

/** A header's long-press (touch) or right-click (mouse) menu. Hiding also collapses, as a click does on desktop. */
function showHeaderMenu(
	x: number,
	y: number,
	collapsed: boolean,
	label: string,
	onToggle: () => void,
	hide: { everywhere: () => void; here: (() => void) | null },
	fold?: HeaderFold
): void {
	const menu = new Menu();
	menu.addItem((item) =>
		item
			.setTitle(collapsed ? "Expand" : "Collapse")
			.setIcon(collapsed ? "chevron-down" : "chevron-right")
			.onClick(onToggle)
	);
	const hideHere = hide.here;
	if (hideHere) {
		menu.addItem((item) => item.setTitle(`Hide “${label}” here`).setIcon("eye-off").onClick(hideHere));
		menu.addItem((item) => item.setTitle(`Hide “${label}” everywhere`).setIcon("eye-off").onClick(hide.everywhere));
	} else {
		menu.addItem((item) => item.setTitle(`Hide “${label}”`).setIcon("eye-off").onClick(hide.everywhere));
	}
	if (fold) {
		menu.addItem((item) =>
			item
				.setTitle(fold.axis === "column" ? "Fold columns to the left" : "Fold rows above")
				.setIcon(fold.axis === "column" ? "chevrons-left" : "chevrons-up")
				.onClick(fold.run)
		);
	}
	menu.showAtPosition({ x, y });
}

/** How long a header waits after a click for a second one (hide here vs everywhere). */
const DOUBLE_CLICK_MS = 250;

/** A header that has columns to its left (or rows above it) to fold away. */
type HeaderFold = { axis: "row" | "column"; run: () => void };

function createToggle(collapsed: boolean): HTMLElement {
	const toggle = document.createElement("span");
	toggle.addClass("pivot-node__toggle");
	toggle.setText(collapsed ? "▸" : "▾");
	return toggle;
}

/** Callback fired when a header is dragged to a new position; `newOrder` is the full, saveable order for that property. */
export type ReorderHandler = (axis: "row" | "column", propertyId: string, newOrder: string[]) => void;

type HeaderDragState = {
	current: { axis: "row" | "column"; propertyId: string; value: string } | null;
};

/** All distinct values seen for each property in an axis tree, in current display order (first occurrence wins). */
function collectValuesByProperty(nodes: PivotAxisNode[]): Map<string, string[]> {
	const out = new Map<string, string[]>();
	const seen = new Map<string, Set<string>>();
	const walk = (list: PivotAxisNode[]) => {
		for (const node of list) {
			let seenForProp = seen.get(node.propertyId);
			if (!seenForProp) {
				seenForProp = new Set();
				seen.set(node.propertyId, seenForProp);
				out.set(node.propertyId, []);
			}
			if (!seenForProp.has(node.value)) {
				seenForProp.add(node.value);
				out.get(node.propertyId)?.push(node.value);
			}
			if (node.children) walk(node.children);
		}
	};
	walk(nodes);
	return out;
}

/** `currentOrder` with `draggedValue` moved to just before `targetValue` — or just after it, so it can go last. */
function reorderValue(currentOrder: string[], draggedValue: string, targetValue: string, after = false): string[] {
	const next = currentOrder.filter((v) => v !== draggedValue);
	const targetIndex = next.indexOf(targetValue);
	if (targetIndex === -1) return currentOrder;
	next.splice(after ? targetIndex + 1 : targetIndex, 0, draggedValue);
	return next;
}

/** Whether a drag over `el` is in its far half: the right half across, the bottom half down. */
function isAfterHalf(el: HTMLElement, event: DragEvent, direction: "horizontal" | "vertical"): boolean {
	const rect = el.getBoundingClientRect();
	return direction === "horizontal"
		? event.clientX > rect.left + rect.width / 2
		: event.clientY > rect.top + rect.height / 2;
}

// ---------------------------------------------------------------------------
// Frozen headers — the row sidebar sticks to the left edge, and each table's
// column headers sit in one band that sticks to the top as a single strip
// (see renderTable), so all its levels freeze together. Everything that
// freezes to the top is stacked under something else: the control bar first,
// then stack headings, each just below the headings enclosing it, then a
// table's header band, then its row labels, each group's just below the
// labels of the groups it's in — at offsets that depend on rendered heights.
// ---------------------------------------------------------------------------

/** A strip that sticks to the top of the board — a stack heading or a table's header band — just below `above`. */
interface StickyBand {
	el: HTMLElement;
	above: StickyBand | null;
}

/**
 * Stack headings sit above every table's header band (z-index 20 in
 * styles.css), and outer headings above inner ones, so when a section
 * scrolls away its headings slide under the ones enclosing them.
 */
const STACK_HEADING_Z_BASE = 100;

/**
 * The row index's width on a phone (200px elsewhere): one line of sideways
 * text, which is how its labels read there (see styles.css).
 */
const PHONE_ROW_INDEX_PX = 22;

/** Boards whose scrolling already re-runs the layout, so re-renders don't pile up listeners. */
const scrollHooked = new WeakSet<HTMLElement>();

function freezeBands(instance: KanbanViewInstance, board: HTMLElement, bands: StickyBand[]): void {
	instance.__pivotStickyObserver?.disconnect();
	instance.__pivotStickyObserver = undefined;
	const layout = () => {
		// Every read before any write, so measuring costs one layout pass.
		const heights = bands.map((band) => band.el.offsetHeight);
		// Recorded in render order, so a band's `above` has always been placed.
		const bottoms = new Map<StickyBand, number>();
		bands.forEach((band, index) => {
			const top = band.above ? (bottoms.get(band.above) ?? 0) : 0;
			bottoms.set(band, top + heights[index]);
			const value = `${top}px`;
			if (band.el.style.top !== value) band.el.style.top = value;
		});
	};
	instance.__pivotRelayout = layout;
	layout();
	// Offsets measured at the wrong moment — a board rendered while hidden
	// reads every height as 0 — get corrected when a strip resizes, and on any
	// scroll, which is the moment they start to matter.
	if (!scrollHooked.has(board)) {
		scrollHooked.add(board);
		board.addEventListener("scroll", () => instance.__pivotRelayout?.(), { passive: true });
	}
	if (typeof ResizeObserver === "undefined" || bands.length === 0) return;
	const observer = new ResizeObserver(() => layout());
	for (const band of bands) observer.observe(band.el);
	instance.__pivotStickyObserver = observer;
}

/**
 * On a phone, each cell's cards are built only once the cell nears the
 * screen: building every card up front is what makes a big board slow there.
 * Until then the cell holds a placeholder about as tall as its cards (see
 * populateCell).
 */
function setUpLazyCards(instance: KanbanViewInstance, board: HTMLElement): void {
	instance.__pivotLazyObserver?.disconnect();
	instance.__pivotLazyObserver = undefined;
	instance.__pivotLazyCards = undefined;
	if (!instance.__pivotPhone || typeof IntersectionObserver === "undefined") return;
	const pending = new Map<Element, () => void>();
	const observer = new IntersectionObserver(
		(entries) => {
			for (const entry of entries) {
				if (!entry.isIntersecting) continue;
				observer.unobserve(entry.target);
				const render = pending.get(entry.target);
				pending.delete(entry.target);
				render?.();
			}
		},
		// A screen ahead in every direction, so cards are usually built before they're scrolled to.
		{ root: board, rootMargin: "100% 100%" }
	);
	instance.__pivotLazyObserver = observer;
	instance.__pivotLazyCards = {
		observe(cell, render) {
			pending.set(cell, render);
			observer.observe(cell);
		},
	};
}

/** Entry point: renders the board into `container` — one pivot table, or one per outer column value when stacking. */
export function renderPivotGrid(
	instance: KanbanViewInstance,
	allTasks: TaskInfo[],
	container: HTMLElement,
	onDrop: DropHandler,
	onReorder: ReorderHandler,
	onToggleQuickFilter: QuickFilterToggleHandler,
	onToggleLevel: LevelToggleHandler,
	onReorderLevel: LevelReorderHandler
): void {
	// The cells scroll in their own pane under the controls bar (not the whole
	// board), so keep that pane's scroll position across rebuilds.
	const oldScroller = container.querySelector<HTMLElement>(":scope > .pivot-scroll");
	const saved = instance.__pivotSavedScroll;
	instance.__pivotSavedScroll = undefined;
	const scrollLeft = oldScroller?.scrollLeft ?? saved?.left ?? 0;
	const scrollTop = oldScroller?.scrollTop ?? saved?.top ?? 0;

	container.empty();
	container.addClass("pivot-board", "kanban-view__board", "kanban-view__board--swimlanes");
	container.style.setProperty("--kanban-swimlane-max-height", `${instance.maxSwimlaneHeight ?? 600}px`);
	// Text size (see renderTextSizeGroup): styles.css zooms card and header text by this.
	container.style.setProperty("--pivot-text-scale", String(clampTextScale(instance.__pivotTextScale) / 100));

	// Worked out on every render rather than once: Obsidian flips its phone
	// flag live as a window crosses phone size (mobile emulation included).
	instance.__pivotTouch = Platform.isMobile;
	instance.__pivotPhone = Platform.isPhone;
	if (instance.__pivotPhone) container.addClass("pivot-board--phone");
	else container.removeClass("pivot-board--phone");

	const rerender = () =>
		renderPivotGrid(instance, allTasks, container, onDrop, onReorder, onToggleQuickFilter, onToggleLevel, onReorderLevel);

	const fullScreen = boardState(instance).fullScreen;
	container.toggleClass("pivot-board--fullscreen", fullScreen);
	if (fullScreen) watchFullScreen(instance, container, rerender);

	// Shared across every stacked table on purpose: a card dragged out of one
	// table can be dropped into another, which is how a task moves between
	// outer values once they're no longer side by side. Made before the top
	// bar, which shows the Move mode's status line.
	const dragState: DragState = {
		current: null,
		moveMode: instance.__pivotTouch === true && boardState(instance).moveMode,
		selected: null,
		selectedEl: null,
		statusEl: null,
	};
	const headerDragState: HeaderDragState = { current: null };

	renderTopBar(
		instance,
		container,
		onToggleLevel,
		onReorderLevel,
		onToggleQuickFilter,
		(key) => {
			const remaining = new Set(instance.__pivotExcludedCoordinates ?? []);
			remaining.delete(key);
			setExcludedCoordinates(instance, remaining);
			rerender();
		},
		dragState,
		rerender
	);

	// The board is a flex column: the controls bar above, then this pane, the
	// only thing that scrolls. Frozen header bands and row labels stick to the
	// pane's edges, so nothing scrolls under them or under the controls bar.
	// Obsidian mobile otherwise takes a sideways swipe here as opening a
	// sidebar, and the board never gets to scroll.
	const scroller = container.createDiv({ cls: "pivot-scroll", attr: { "data-ignore-swipe": "true" } });
	setUpLazyCards(instance, scroller);

	const tasks = excludeSelectedCoordinates(
		instance,
		applyQuickFilters(instance, applyOptionFilters(instance, allTasks))
	);

	// Effective, not raw — a disabled level is skipped entirely (remaining
	// levels collapse up), so anything deciding "do we even have rows/columns
	// configured" needs to agree with what buildRowTree/buildColumnTree
	// actually built, or an all-disabled axis would render nothing at all
	// instead of falling back to the single-row/column case below.
	const colProps = getEffectiveAxisProperties(instance, "column");

	// Folds, worked out once over the whole board — before any table is built,
	// since each table reads them (see FoldContext).
	const fold = computeFolds(instance, tasks, colProps.length > 0);
	instance.__pivotFold = fold;

	// Column *structure* (which values exist, in what order) is computed once
	// from the full visible task set so every row — and every stacked table —
	// shares the same columns; cells then filter down to their own tasks. With
	// rows folded, from the tasks in the rows still showing, so hide-empty and
	// Mask None judge the columns by what's on screen.
	const columnSource = fold.rowTasks ? tasks.filter((task) => fold.rowTasks?.has(task)) : tasks;
	const columnTree = colProps.length > 0 ? buildColumnTree(instance, columnSource) : [];
	// Collected from the whole tree even when stacking (and folding), so
	// dragging a header to reorder writes a complete order for that property
	// rather than one built from whatever happens to be showing.
	const columnValuesByProperty = collectValuesByProperty(
		fold.rowTasks && colProps.length > 0 ? buildColumnTree(instance, tasks) : columnTree
	);
	// Root of the frozen-band chain: the top edge of the scroll pane. Everything
	// that freezes (stack headings, header bands, row labels) sits below it.
	const topBand: StickyBand = { el: scroller.createDiv({ cls: "pivot-scroll__anchor" }), above: null };
	const bands: StickyBand[] = [topBand];
	const stacking: StackContext = {
		instance,
		dragState,
		headerDragState,
		onDrop,
		onReorder,
		rerender,
		bands,
	};

	// Splits rows into side-by-side tables when "Stack rows →" is on, inside
	// whatever column section this is; otherwise one table.
	const renderRowsThenTable = (
		sectionTasks: TaskInfo[],
		colNodes: PivotAxisNode[],
		colPath: PathSegment[],
		host: HTMLElement,
		above: StickyBand
	) => {
		const rowProps = getEffectiveAxisProperties(instance, "row");
		if (instance.__pivotStackRows !== true || rowProps.length === 0) {
			renderTable(instance, sectionTasks, colNodes, colPath, columnValuesByProperty, host, dragState, headerDragState, onDrop, onReorder, rerender, bands, above);
			return;
		}
		// Built per column section, so hide-empty-rows drops what's empty in
		// this section only — the same as a stacked table's own row index —
		// and from the unfolded columns only, for the same reason.
		const rowTree = buildRowTree(instance, inShownColumns(instance, sectionTasks));
		const rowValuesByProperty = collectValuesByProperty(buildRowTree(instance, sectionTasks));
		renderStackedSections(stacking, "row", rowTree, [], 0, rowProps.length - 2, true, rowValuesByProperty, host, above, rowStackFold(instance),
			(node, children, path, section, headingBand) =>
				renderTable(instance, node.tasks, colNodes, colPath, columnValuesByProperty, section, dragState, headerDragState, onDrop, onReorder, rerender, bands, headingBand,
					{ nodes: children, parentPath: path, valuesByProperty: rowValuesByProperty })
		);
	};

	const stackColumns = instance.__pivotStackColumns === true;
	if (instance.__pivotListLayout === true) {
		renderList(instance, tasks, columnTree, scroller, dragState, headerDragState, onDrop, onReorder, rerender, bands, topBand);
	} else if (stackColumns && colProps.length > 0) {
		renderStackedSections(
			stacking,
			"column",
			columnTree,
			[],
			0,
			// Every level but the innermost becomes a heading; the innermost
			// stays as the columns of each leaf table, since stacking that one
			// too would leave nothing but single-column tables. With one level
			// configured this is -1, so each value is a heading over a single
			// column, which is the only thing it can mean.
			colProps.length - 2,
			false,
			columnValuesByProperty,
			scroller,
			topBand,
			columnStackFold(instance),
			(node, children, path, section, headingBand) =>
				renderRowsThenTable(node.tasks, children, path, section, headingBand)
		);
	} else {
		renderRowsThenTable(tasks, columnTree, [], scroller, topBand);
	}
	freezeBands(instance, scroller, bands);
	scroller.scrollLeft = scrollLeft;
	scroller.scrollTop = scrollTop;
	// Again once laid out: the board can still be hidden mid-swap, and lazily
	// filled cells only reach full size on the next frame.
	if (scrollLeft || scrollTop)
		window.requestAnimationFrame(() => {
			if (scroller.scrollLeft !== scrollLeft) scroller.scrollLeft = scrollLeft;
			if (scroller.scrollTop !== scrollTop) scroller.scrollTop = scrollTop;
		});
}

/** What every stacked section needs from renderPivotGrid, passed down whole. */
interface StackContext {
	instance: KanbanViewInstance;
	dragState: DragState;
	headerDragState: HeaderDragState;
	onDrop: DropHandler;
	onReorder: ReorderHandler;
	rerender: () => void;
	bands: StickyBand[];
}

/**
 * Where stacking stops: renders what goes under a heading at the last stacked
 * level (or a collapsed heading at any level). `children` is that heading's
 * subtree, empty once collapsed.
 */
type StackLeafRenderer = (
	node: PivotAxisNode,
	children: PivotAxisNode[],
	path: PathSegment[],
	section: HTMLElement,
	headingBand: StickyBand
) => void;

/**
 * A fold, as stacking sees it: which sections lie wholly before the anchor
 * (and so fold away), and which headings have anything before them left to
 * fold. Worked out over the whole tree the stack is cut from, since the
 * anchor can be in any section, at any level.
 */
interface StackFold {
	folded: (path: PathSegment[]) => boolean;
	canFold: (path: PathSegment[]) => boolean;
}

/** Columns: by board-wide leaf position (see computeFolds), collapse included. */
function columnStackFold(instance: KanbanViewInstance): StackFold {
	const fold = instance.__pivotFold;
	const position = (path: PathSegment[]) => fold?.columnOrder.get(pathKey(path));
	const foldedBefore = fold?.columnAnchorStart ?? 0;
	return {
		folded: (path) => {
			const at = position(path);
			return at !== undefined && at.end <= foldedBefore;
		},
		canFold: (path) => (position(path)?.start ?? 0) > foldedBefore,
	};
}

/**
 * Rows: by board-wide position read top to bottom (see computeFolds), so a
 * section folds the same whether or not its own rows include the anchor. The
 * anchor's enclosing groups never fold, as in a table (see foldRowsAbove).
 */
function rowStackFold(instance: KanbanViewInstance): StackFold {
	const fold = instance.__pivotFold;
	const anchorIndex = fold?.rowAnchorIndex ?? -1;
	const anchorPath = fold?.rowAnchorPath ?? [];
	// Path keys in board-wide order; a key is a group of `key` when `key` starts with it and "/".
	const keys = fold ? [...fold.rowOrder.keys()] : [];
	const indexOf = (path: PathSegment[]) => fold?.rowOrder.get(pathKey(path)) ?? -1;
	return {
		folded: (path) => {
			if (anchorIndex <= 0) return false;
			const index = indexOf(path);
			return index >= 0 && index < anchorIndex && !isPathPrefix(path, anchorPath);
		},
		canFold: (path) => {
			const index = indexOf(path);
			const from = Math.max(anchorIndex, 0);
			const key = pathKey(path);
			return index > from && keys.slice(from, index).some((above) => !key.startsWith(`${above}/`));
		},
	};
}

/** Row values chosen by stacking: a table's row index is `nodes`, under `parentPath`. */
interface RowSubtree {
	nodes: PivotAxisNode[];
	parentPath: PathSegment[];
	// From the whole row tree the stack was cut from, so dragging a row header
	// to reorder writes a complete order for that property.
	valuesByProperty: Map<string, string[]>;
}

/**
 * Turns each value at this depth of one axis into a heading with its own
 * stacked content under it, recursing until `lastHeadingDepth`, where `leaf`
 * renders what's left. So a status → action → item column hierarchy stacks as
 * a status heading, an action heading beneath it, and a table of items under
 * that — trading a board too wide to scan for a taller one made of narrow
 * tables. `horizontal` lays each level's sections side by side instead of top
 * to bottom: for columns that keeps the board short, and for rows ("Stack rows
 * →") it trades a board too tall to scan for a wider one.
 */
function renderStackedSections(
	ctx: StackContext,
	axis: "row" | "column",
	nodes: PivotAxisNode[],
	parentPath: PathSegment[],
	depth: number,
	lastHeadingDepth: number,
	horizontal: boolean,
	valuesByProperty: Map<string, string[]>,
	host: HTMLElement,
	above: StickyBand,
	fold: StackFold,
	leaf: StackLeafRenderer
): void {
	const { instance } = ctx;
	const prefix = axis === "row" ? "R" : "C";
	// Side by side: the sections share one row, each as wide as its tables.
	const parent = horizontal ? host.createDiv({ cls: "pivot-stack-row" }) : host;
	const pathOf = (node: PivotAxisNode): PathSegment[] => [...parentPath, { propertyId: node.propertyId, value: node.value }];
	// Sections wholly before the fold anchor go, leaving one strip in their
	// place — across the top when the sections run downward, down the side
	// when they run across. The section holding the anchor stays, and folds
	// its own earlier sections (or rows, or columns) the same way.
	const shown = nodes.filter((node) => !fold.folded(pathOf(node)));
	const foldedCount = nodes.length - shown.length;
	if (foldedCount > 0) {
		renderFoldStrip(
			parent,
			horizontal ? "column" : "row",
			`${foldedCount} section${foldedCount === 1 ? "" : "s"} folded — click to show`,
			() => {
				setFoldAnchor(instance, axis, "");
				ctx.rerender();
			}
		);
	}
	for (const node of shown) {
		const path = pathOf(node);
		const key = `${prefix}:${pathKey(path)}`;
		const section = parent.createDiv({ cls: "pivot-stack-section" });
		if (depth > 0 && !horizontal) section.addClass("pivot-stack-section--nested");
		if (horizontal) section.addClass("pivot-stack-section--horizontal");
		const heading = section.createDiv({ cls: "pivot-stack-heading kanban-view__column-header-cell" });
		if (depth > 0) heading.addClass("pivot-stack-heading--sub");
		// Frozen just below the headings enclosing it, with its own table's
		// column headers frozen below it in turn — so the outer values stay in
		// view however far down a long table scrolls. Column headings outrank
		// row headings, since rows only ever stack inside a column section.
		heading.style.zIndex = String(STACK_HEADING_Z_BASE + (axis === "column" ? 50 : 0) + lastHeadingDepth - depth);
		const headingBand: StickyBand = { el: heading, above };
		ctx.bands.push(headingBand);
		renderHeaderContent(
			instance,
			heading,
			node,
			key,
			axis,
			valuesByProperty,
			ctx.headerDragState,
			ctx.onReorder,
			() => {
				toggleCollapsed(instance, key);
				ctx.rerender();
			},
			hideActions(instance, key, path, ctx.rerender),
			fold.canFold(path)
				? {
						axis,
						run: () => {
							setFoldAnchor(instance, axis, pathKey(path));
							ctx.rerender();
						},
					}
				: undefined,
			// Sections run across when side by side, down otherwise.
			horizontal ? "horizontal" : "vertical"
		);
		attachHeaderDropTarget(heading, axis, path, ctx.dragState, ctx.onDrop);

		// Collapsing a heading drops everything below it, leaving one column
		// (or row) of whatever it holds — the stacked equivalent of collapsing a
		// spanning header. A value with nothing under it lands here too, which
		// is why this falls through to `leaf` rather than recursing on nothing.
		const children = isCollapsed(instance, key) ? [] : (node.children ?? []);
		if (depth < lastHeadingDepth && children.length > 0) {
			renderStackedSections(ctx, axis, children, path, depth + 1, lastHeadingDepth, horizontal, valuesByProperty, section, headingBand, fold, leaf);
			continue;
		}
		leaf(node, children, path, section, headingBand);
	}
}

/**
 * "List": the pivot as nested sections instead of a grid. Each row value is a
 * section with its sub-rows nested inside; in the innermost ones, each column
 * value that has cards is a group, labelled with that column's coordinates.
 * Nothing sits side by side, so a phone never scrolls sideways. Section
 * headers freeze under the headers of the sections they're in, like stack
 * headings, and every header and group still takes drops (and Move taps).
 */
function renderList(
	instance: KanbanViewInstance,
	tasks: TaskInfo[],
	columnTree: PivotAxisNode[],
	host: HTMLElement,
	dragState: DragState,
	headerDragState: HeaderDragState,
	onDrop: DropHandler,
	onReorder: ReorderHandler,
	rerender: () => void,
	bands: StickyBand[],
	above: StickyBand
): void {
	const list = host.createDiv({ cls: "pivot-list" });
	const rowTree = buildRowTree(instance, tasks);
	const rowValuesByProperty = collectValuesByProperty(rowTree);
	const leafColumns = collectLeafColumns(assignColumnLayout(instance, columnTree, [], { value: 0 }));
	const rowLevels = getEffectiveAxisProperties(instance, "row").length;

	const renderGroups = (parent: HTMLElement, rowTasks: TaskInfo[], rowPath: PathSegment[]) => {
		let shown = 0;
		for (const col of leafColumns) {
			const cellTasks = intersectByPath(rowTasks, col.path, instance);
			if (cellTasks.length === 0) continue;
			shown += 1;
			const group = parent.createDiv({ cls: "pivot-list__group pivot-cell kanban-view__swimlane-column" });
			renderCompactLabel(instance, group, col.path);
			populateCell(instance, group, cellTasks, rowPath, col.path, dragState, onDrop);
		}
		// No column levels, or nothing in any column: one group for the whole
		// row, which still takes drops (moving a card into the row only).
		if (shown === 0) {
			const group = parent.createDiv({ cls: "pivot-list__group pivot-cell kanban-view__swimlane-column" });
			populateCell(instance, group, leafColumns.length === 0 ? rowTasks : [], rowPath, [], dragState, onDrop);
		}
	};

	const renderSections = (
		parent: HTMLElement,
		nodes: PivotAxisNode[],
		parentPath: PathSegment[],
		depth: number,
		above: StickyBand
	) => {
		for (const node of nodes) {
			const path: PathSegment[] = [...parentPath, { propertyId: node.propertyId, value: node.value }];
			const key = `R:${pathKey(path)}`;
			const section = parent.createDiv({
				cls: depth > 0 ? "pivot-list__section pivot-list__section--nested" : "pivot-list__section",
			});
			const header = section.createDiv({ cls: "pivot-list__header" });
			// Deeper sections stack lower, so a finished section's frozen header
			// slides under the one enclosing it.
			header.style.zIndex = String(STACK_HEADING_Z_BASE + rowLevels - 1 - depth);
			const band: StickyBand = { el: header, above };
			bands.push(band);
			renderHeaderContent(
				instance,
				header,
				node,
				key,
				"row",
				rowValuesByProperty,
				headerDragState,
				onReorder,
				() => {
					toggleCollapsed(instance, key);
					rerender();
				},
				hideActions(instance, key, path, rerender)
			);
			attachHeaderDropTarget(header, "row", path, dragState, onDrop);
			if (node.children && !isCollapsed(instance, key)) renderSections(section, node.children, path, depth + 1, band);
			else renderGroups(section, node.tasks, path);
		}
	};

	if (rowLevels > 0) renderSections(list, rowTree, [], 0, above);
	else renderGroups(list, tasks, []);
}

/**
 * One pivot table: the row sidebar, the column headers below `colParentPath`,
 * and the cells at their intersections. Column stacking calls this once per
 * leaf heading with that heading's subtree; otherwise it's called once with
 * the whole column tree. Row stacking passes `rows`, the row values under its
 * heading; otherwise the rows are built here from `tasks`.
 */
function renderTable(
	instance: KanbanViewInstance,
	tasks: TaskInfo[],
	columnTree: PivotAxisNode[],
	colParentPath: PathSegment[],
	columnValuesByProperty: Map<string, string[]>,
	host: HTMLElement,
	dragState: DragState,
	headerDragState: HeaderDragState,
	onDrop: DropHandler,
	onReorder: ReorderHandler,
	rerender: () => void,
	bands: StickyBand[],
	above: StickyBand,
	rows?: RowSubtree
): void {
	// Rebuilt per table rather than shared: with hide-empty-rows on, each
	// stacked table then drops the rows *it* has nothing in, instead of only
	// the rows empty across the entire board. With it off, declared values
	// seed identically everywhere, so the tables still line up.
	// Built from the unfolded columns' tasks only, so hide-empty-rows (and the
	// counts) go by what this table actually shows.
	const rowTasks = inShownColumns(instance, tasks);
	const rowTree = rows ? rows.nodes : getEffectiveAxisProperties(instance, "row").length > 0 ? buildRowTree(instance, rowTasks) : [];
	const rowParentPath = rows?.parentPath ?? [];
	const rowValuesByProperty = rows?.valuesByProperty ?? collectValuesByProperty(rowTree);
	const rowEntries: RowLayoutEntry[] = [];
	if (rowTree.length > 0) {
		flattenRows(instance, rowTree, rowParentPath, 0, rowEntries);
	} else {
		// No row levels left — none configured, or a stacked row heading at
		// the innermost level or collapsed: one row holding everything, whose
		// drops keep the heading's row values.
		rowEntries.push({ node: { propertyId: "", value: "", tasks: rowTasks, count: rowTasks.length, children: null }, path: rowParentPath, depth: 0, isLeaf: true, collapsedHere: false });
	}

	const grid = host.createDiv({ cls: "pivot-grid" });

	const fullColumnLayout = assignColumnLayout(instance, columnTree, colParentPath, { value: 0 });
	const hasColumns = fullColumnLayout.length > 0;

	// Compaction gives up alignment with one of the two indexes: packing each
	// column's cells upward (compact cols) moves them off their rows in the
	// sidebar, and packing each row's cells leftward (compact rows) moves them
	// out from under their column headers. An index that no longer lines up
	// would only point at the wrong cells, so it isn't drawn at all — each
	// compacted cell's label names its coordinates instead. Compact cols wins
	// when both are on, as it does when placing the cells below.
	const compactColumns = instance.__pivotCompactColumnCells === true && hasColumns;
	const compactRows = !compactColumns && instance.__pivotCompactRowCells === true && hasColumns;
	const showRowIndex = rowTree.length > 0 && !compactColumns;

	// Folding: every column left of the fold goes into one strip, and every
	// row above it into another (keeping the anchor's enclosing group labels,
	// so it still reads in context). Only along an index that's drawn —
	// compaction hides the one it can't line up with. Judged by board-wide
	// position (see computeFolds), so a table folds the same stretch whether or
	// not it has the anchor itself — a stacked table that lacks the anchor row,
	// say, or the transposed counterpart of one.
	const fold = instance.__pivotFold;
	let columnLayout = fullColumnLayout;
	let foldedColumns = 0;
	if (!compactRows && fold && fold.columnAnchorStart > 0) {
		columnLayout = assignColumnLayout(instance, dropFoldedColumns(columnTree, colParentPath, fold), colParentPath, { value: 0 });
		foldedColumns = collectLeafColumns(fullColumnLayout).length - collectLeafColumns(columnLayout).length;
	}
	const leafColumns = collectLeafColumns(columnLayout);
	const headerRows: ColumnLayoutNode[][] = [];
	collectHeaderRows(columnLayout, 0, headerRows);
	// The grid column the first visible leaf column sits in: past the row
	// index, and past the fold strip when there is one.
	const colOffset = foldedColumns > 0 ? 3 : 2;

	const foldedRows = showRowIndex ? foldRowsAbove(rowEntries, fold) : 0;

	// Taken from the tree rather than the configured level count: a stacked
	// table starts one level down, and a fully collapsed one has no headers
	// at all, so the body has to begin at whatever depth actually rendered.
	const headerRowCount = compactRows ? 0 : headerRows.length;
	// The fold strip for rows, when there is one, is the body's first row.
	const firstBodyRow = headerRowCount + 1 + (foldedRows > 0 ? 1 : 0);

	// Every column-header row goes in one band spanning the whole grid: a
	// subgrid, so its cells still line up with the columns below. The band is
	// what sticks to the top, taking all its levels with it as a single strip
	// — on a phone too, so the outer column values never scroll out of sight.
	const phone = instance.__pivotPhone === true;
	let headerBand: HTMLElement | null = null;
	// What the row labels freeze beneath: this table's column headers, or
	// whatever is frozen above the table when it has none.
	let tableTop: StickyBand = above;
	if (headerRowCount > 0) {
		headerBand = grid.createDiv({ cls: "pivot-grid__header-band" });
		headerBand.style.gridRow = `1 / span ${headerRowCount}`;
		headerBand.style.gridColumn = "1 / -1";
		tableTop = { el: headerBand, above };
		bands.push(tableTop);

		// Corner cell (column 1, every header row): pinned to the left edge
		// inside the band, over where the frozen rows and columns meet.
		if (showRowIndex) {
			const corner = headerBand.createDiv({ cls: "pivot-grid__corner kanban-view__swimlane-label" });
			corner.style.gridRow = `1 / span ${headerRowCount}`;
			corner.style.gridColumn = "1";
		}
	}

	// Fixed-size tracks on purpose — compactness is the point. Growing
	// columns/labels to fill the viewport (e.g. with `1fr`) would fight the
	// configured column width; the grid should overflow and scroll instead.
	//
	// "Fit columns" swaps the fixed width for fit-content(width), which is
	// min(max-content, max(min-content, width)) — each column shrinks to
	// whatever it's currently showing, and the configured width becomes a
	// ceiling rather than an exact size. Columns whose only content is a
	// short header and "No tasks" collapse to almost nothing, which is where
	// the horizontal space on a wide board actually goes. The 150px floor
	// comes from .pivot-grid--fit's min-width in styles.css: fit-content()
	// can't be wrapped in minmax(), but it does respect the items' own
	// minimum size, so constraining the cells raises the whole track.
	//
	// On a phone the row index narrows and no column gets wider than most of
	// the screen, so a column always fits with the index beside it.
	const rowHeaderWidth = showRowIndex ? (phone ? PHONE_ROW_INDEX_PX : 200) : 0;
	const columnWidth = instance.columnWidth ?? 220;
	const width = phone ? `min(${columnWidth}px, 85vw)` : `${columnWidth}px`;
	const columnTrack = instance.__pivotFitColumnWidth ? `fit-content(${width})` : width;
	if (instance.__pivotFitColumnWidth) grid.addClass("pivot-grid--fit");
	const foldTrack = foldedColumns > 0 ? `${FOLD_STRIP_PX}px ` : "";
	grid.style.gridTemplateColumns = `${rowHeaderWidth}px ${foldTrack}repeat(${Math.max(leafColumns.length, 1)}, ${columnTrack})`;
	// Where a snapped column should line up on a phone: just right of the index.
	grid.style.setProperty("--pivot-sidebar-width", `${rowHeaderWidth}px`);

	const unfold = (axis: "row" | "column") => () => {
		setFoldAnchor(instance, axis, "");
		rerender();
	};
	if (foldedColumns > 0) {
		// The strip down the folded columns' place: in the header band, so it
		// freezes with the headers, and again beside the body. Either unfolds.
		const title = `${foldedColumns} column${foldedColumns === 1 ? "" : "s"} folded — click to show`;
		const bodyStrip = renderFoldStrip(grid, "column", title, unfold("column"));
		bodyStrip.style.gridRow = `${firstBodyRow} / span ${compactColumns ? 1 : Math.max(rowEntries.length, 1)}`;
		bodyStrip.style.gridColumn = "2";
		if (headerBand) {
			const headStrip = renderFoldStrip(headerBand, "column", title, unfold("column"));
			headStrip.style.gridRow = `1 / span ${headerRowCount}`;
			headStrip.style.gridColumn = "2";
		}
	}
	if (foldedRows > 0) {
		const strip = renderFoldStrip(grid, "row", `${foldedRows} row${foldedRows === 1 ? "" : "s"} folded — click to show`, unfold("row"));
		strip.style.gridRow = String(headerRowCount + 1);
		strip.style.gridColumn = "1 / -1";
	}

	for (let depth = 0; depth < headerRowCount && headerBand; depth++) {
		for (const node of headerRows[depth]) {
			const key = `C:${pathKey(node.path)}`;
			const header = headerBand.createDiv({
				cls: "pivot-grid__col-header kanban-view__column-header-cell",
			});
			header.style.gridRow = String(depth + 1);
			header.style.gridColumn = `${node.startCol + colOffset} / span ${node.span}`;
			tintByPath(instance, header, node.path, "kanban-view__column-header-cell--status-colored");
			renderHeaderContent(
				instance,
				header,
				node,
				key,
				"column",
				columnValuesByProperty,
				headerDragState,
				onReorder,
				() => {
					toggleCollapsed(instance, key);
					rerender();
				},
				// Clicking the card does everything the arrow does (collapse) plus
				// hides the coordinate — one combined action, one re-render.
				hideActions(instance, key, node.path, rerender),
				// Nothing to fold for a header already at the left edge.
				node.startCol > 0
					? {
							axis: "column",
							run: () => {
								setFoldAnchor(instance, "column", pathKey(node.path));
								rerender();
							},
						}
					: undefined
			);
			attachHeaderDropTarget(header, "column", node.path, dragState, onDrop);
		}
	}

	// --- Rows: sidebar + group dividers first. Compaction never moves this
	// layout — it only decides which *cells* go beside it, or, for compact
	// cols, hides it outright. ---
	//
	// The row index is one band down the left edge — a subgrid, so each label
	// still lines up with its row — that freezes as a single pane: the column
	// header band, transposed. Labels frozen one by one don't read as a pane
	// (and TaskNotes unfreezes its own row labels on mobile).
	let rowBand: HTMLElement | null = null;
	if (showRowIndex && rowEntries.length > 0) {
		rowBand = grid.createDiv({ cls: "pivot-grid__row-band" });
		rowBand.style.gridRow = `${firstBodyRow} / span ${rowEntries.length}`;
		rowBand.style.gridColumn = "1";
	}
	// Each group of rows is a section of the band — a nested subgrid spanning
	// its own heading row and every row under it — so the group's label can
	// freeze below the column headers (and the labels of the groups it sits
	// in) for exactly as long as its rows are on screen, then scroll away with
	// the last of them. A leaf's label freezes the same way within its own row,
	// which on a phone, where rows are as tall as their cards, keeps the value
	// beside the cards as they scroll past.
	type OpenGroup = { el: HTMLElement; firstRow: number; depth: number; band: StickyBand };
	const openGroups: OpenGroup[] = [];
	const deepest = rowEntries.reduce((max, entry) => Math.max(max, entry.depth), 0);
	let bodyRow = firstBodyRow;
	const leafRowPositions: { entry: RowLayoutEntry; bodyRow: number }[] = [];
	rowEntries.forEach((entry, index) => {
		const sidebarKey = `R:${pathKey(entry.path)}`;
		// Leaf rows get the real ".kanban-view__swimlane-label" (sized for an
		// actual data row — title + count stacked, min-height for cards next
		// to it). Group/parent rows render no cells at all, so that same
		// min-height (72px natively) left them as a tall, empty-looking gap;
		// give them a much lighter divider style instead.
		const sidebarClass = entry.isLeaf
			? "pivot-grid__row-header kanban-view__swimlane-label"
			: "pivot-grid__row-header pivot-row-group-header";
		while (openGroups.length > 0 && openGroups[openGroups.length - 1].depth >= entry.depth) openGroups.pop();
		const enclosing = openGroups[openGroups.length - 1];
		if (rowBand) {
			// Rows are numbered from the first row of whatever holds them.
			let host = enclosing?.el ?? rowBand;
			let row = bodyRow - (enclosing?.firstRow ?? firstBodyRow) + 1;
			let section: HTMLElement | null = null;
			if (!entry.isLeaf) {
				let span = 1;
				while (index + span < rowEntries.length && rowEntries[index + span].depth > entry.depth) span += 1;
				section = host.createDiv({ cls: "pivot-grid__row-group" });
				section.style.gridRow = `${row} / span ${span}`;
				section.style.gridColumn = "1";
				host = section;
				row = 1;
			}
			const sidebar = host.createDiv({ cls: sidebarClass });
			sidebar.style.gridRow = String(row);
			sidebar.style.gridColumn = "1";
			// On a phone only a group's label is indented: it reads across its
			// row, while a leaf's runs down its own.
			if (!phone) sidebar.style.paddingLeft = `${entry.depth * 32 + 6}px`;
			else if (!entry.isLeaf) sidebar.style.paddingLeft = `${entry.depth * 10 + 4}px`;
			// A phone's sideways leaf label sits on a track filling its row, so
			// the label's length never sets the row's height (see styles.css).
			const labelHost = phone && entry.isLeaf ? sidebar.createDiv({ cls: "pivot-row-label__track" }) : sidebar;
			const label = renderHeaderContent(
				instance,
				labelHost,
				entry.node,
				sidebarKey,
				"row",
				rowValuesByProperty,
				headerDragState,
				onReorder,
				() => {
					toggleCollapsed(instance, sidebarKey);
					rerender();
				},
				// Clicking the card does everything the arrow does (collapse) plus
				// hides the coordinate — one combined action, one re-render.
				hideActions(instance, sidebarKey, entry.path, rerender),
				// Only where something above isn't one of this row's own groups,
				// which folding keeps anyway.
				rowEntries.slice(0, index).some((above) => !isPathPrefix(above.path, entry.path))
					? {
							axis: "row",
							run: () => {
								setFoldAnchor(instance, "row", pathKey(entry.path));
								rerender();
							},
						}
					: undefined
			);
			attachHeaderDropTarget(sidebar, "row", entry.path, dragState, onDrop);

			// A group's whole label cell freezes, a leaf's label inside its
			// cell. Outer groups paint over inner ones, and every group over
			// the leaves, so a finished section's label slides under the ones
			// still frozen above it.
			const band: StickyBand = { el: section ? sidebar : label, above: enclosing?.band ?? tableTop };
			bands.push(band);
			if (section) {
				sidebar.style.zIndex = String(2 + deepest - entry.depth);
				openGroups.push({ el: section, firstRow: bodyRow, depth: entry.depth, band });
			}
		}

		if (!entry.isLeaf) {
			if (showRowIndex && leafColumns.length > 0) {
				const divider = grid.createDiv({ cls: "pivot-row-group-divider" });
				divider.style.gridRow = String(bodyRow);
				divider.style.gridColumn = `${colOffset} / span ${leafColumns.length}`;
			}
			bodyRow += 1;
			return;
		}

		leafRowPositions.push({ entry, bodyRow });
		bodyRow += 1;
	});

	// --- Cells ---
	if (leafColumns.length === 0) {
		for (const { entry, bodyRow: row } of leafRowPositions) {
			const cell = grid.createDiv({ cls: "pivot-cell kanban-view__swimlane-column" });
			cell.style.gridRow = String(row);
			cell.style.gridColumn = "2";
			populateCell(instance, cell, entry.node.tasks, entry.path, [], dragState, onDrop);
		}
	} else if (compactColumns) {
		// Each column packs its non-empty cells upward in a stack of its own,
		// not on rows shared with the neighbouring columns: on a shared row a
		// short cell stretches to the tallest cell beside it, putting back the
		// very space compaction is for. The columns no longer line up with any
		// row — the explicit trade-off for the space saved — so the row
		// sidebar is hidden and each cell gets an inline label naming its row.
		for (const col of leafColumns) {
			// The stack fills the whole body (as tall as the tallest column)
			// and is the column's drop zone: a drop anywhere in the column that
			// isn't on a cell — under a short column, or anywhere in an empty
			// one — moves the card into this column and keeps its row, which
			// is all a drop on one of its cells does too.
			const stack = grid.createDiv({ cls: "pivot-column-stack pivot-drop-zone" });
			stack.style.gridRow = String(firstBodyRow);
			stack.style.gridColumn = String(col.startCol + colOffset);
			attachDropTarget(stack, alongAxis("column", col.path), dragState, onDrop, "pivot-drop-zone--drag-over");
			for (const { entry } of leafRowPositions) {
				const cellTasks = intersectByPath(entry.node.tasks, col.path, instance);
				if (cellTasks.length === 0) continue;
				const cell = stack.createDiv({ cls: "pivot-cell pivot-cell--compact kanban-view__swimlane-column" });
				populateCell(instance, cell, cellTasks, entry.path, col.path, dragState, onDrop, "row");
			}
		}
	} else if (compactRows) {
		// Pack each row's non-empty cells leftward independently of the
		// shared column grid — loses alignment with the column headers, so
		// those are hidden and each cell gets an inline label naming its
		// column instead.
		for (const { entry, bodyRow: row } of leafRowPositions) {
			const nonEmpty = leafColumns
				.map((col) => ({
					col,
					cellTasks: intersectByPath(entry.node.tasks, col.path, instance),
				}))
				.filter(({ cellTasks }) => cellTasks.length > 0);
			if (nonEmpty.length === 0) {
				// A row with nothing in it: one cell across the whole row, which
				// (like the zone below) moves a dropped card into this row only.
				const cell = grid.createDiv({ cls: "pivot-cell kanban-view__swimlane-column" });
				cell.style.gridRow = String(row);
				cell.style.gridColumn = `2 / span ${leafColumns.length}`;
				populateCell(instance, cell, [], entry.path, [], dragState, onDrop, "column");
				continue;
			}
			// The rows are still aligned, so a row is still somewhere to drop a
			// card: this zone sits behind the packed cells across the row's full
			// width, and a drop to the right of them moves the card into this
			// row, keeping its columns.
			const zone = grid.createDiv({ cls: "pivot-drop-zone" });
			zone.style.gridRow = String(row);
			zone.style.gridColumn = `2 / span ${leafColumns.length}`;
			attachDropTarget(zone, alongAxis("row", entry.path), dragState, onDrop, "pivot-drop-zone--drag-over");
			nonEmpty.forEach(({ col, cellTasks }, index) => {
				const cell = grid.createDiv({ cls: "pivot-cell pivot-cell--compact kanban-view__swimlane-column" });
				cell.style.gridRow = String(row);
				cell.style.gridColumn = String(index + 2);
				populateCell(instance, cell, cellTasks, entry.path, col.path, dragState, onDrop, "column");
			});
		}
	} else {
		for (const { entry, bodyRow: row } of leafRowPositions) {
			for (const col of leafColumns) {
				// A collapsed column is all of its sub-columns merged, the same as
				// a collapsed row: its path stops at the collapsed level, so this
				// takes every task under it.
				const cellTasks = intersectByPath(entry.node.tasks, col.path, instance);
				const cell = grid.createDiv({ cls: "pivot-cell kanban-view__swimlane-column" });
				cell.style.gridRow = String(row);
				cell.style.gridColumn = String(col.startCol + colOffset);
				populateCell(instance, cell, cellTasks, entry.path, col.path, dragState, onDrop);
			}
		}
	}
}

/**
 * The label on a compacted cell — "domain: Fulfillment › focus: Outdoors" —
 * standing in for the index that compaction hid. The values are what that
 * index would have shown, so they carry the emphasis; the property names
 * around them stay muted.
 */
function renderCompactLabel(instance: KanbanViewInstance, cell: HTMLElement, path: PathSegment[]): void {
	const label = cell.createDiv({ cls: "pivot-cell__compact-label" });
	const plain: string[] = [];
	path.forEach((segment, index) => {
		if (index > 0) label.appendText(" › ");
		const property = stripPropertyPrefix(segment.propertyId);
		// "None" renders blank as a header (see displayLabel), but a blank
		// after "focus:" here would read as a glitch, so it's spelled out —
		// unemphasized, since it isn't a real value.
		const value = displayLabel(instance, segment.propertyId, segment.value);
		label.appendText(`${property}: `);
		label.createSpan({
			cls: value ? "pivot-cell__compact-value" : "pivot-cell__compact-value pivot-cell__compact-value--none",
			text: value || segment.value,
		});
		plain.push(`${property}: ${value || segment.value}`);
	});
	// The label truncates with an ellipsis in a narrow column.
	label.setAttribute("title", plain.join(" › "));
}

function renderHeaderContent(
	instance: KanbanViewInstance,
	container: HTMLElement,
	node: PivotAxisNode,
	key: string,
	axis: "row" | "column",
	valuesByProperty: Map<string, string[]>,
	headerDragState: HeaderDragState,
	onReorder: ReorderHandler,
	onToggle: () => void,
	hide: { everywhere: () => void; here: (() => void) | null },
	fold?: HeaderFold,
	// How this header's values run, for drag-to-reorder: across for columns
	// and down for rows by default; stack headings run the other way.
	reorderDirection?: "horizontal" | "vertical"
): HTMLElement {
	// A dedicated inner row, rather than putting our flex-row layout directly
	// on `container`: for row sidebars, `container` is ".kanban-view__swimlane-label",
	// which is itself a flex *column* (title stacked above count) — fighting
	// that with our own flex-row on the same element was what put the toggle
	// and label on separate lines. Nesting keeps both layouts intact.
	const header = container.createDiv({
		cls: axis === "row" ? "pivot-node__header" : "pivot-node__header pivot-node__header--center",
	});

	// Drag handle to manually reorder sibling values for this property —
	// same affordance as the native board's column drag handle, persisted
	// the same way (an order list keyed by property, applied wherever that
	// property is used as a row/column level).
	if (node.propertyId) {
		const dragHandle = header.createSpan({ cls: "kanban-view__drag-handle pivot-node__drag-handle" });
		setIcon(dragHandle, "grip-vertical");
		dragHandle.setAttribute("draggable", "true");
		// Its own tooltip, or it shows the header's hide instructions.
		dragHandle.setAttribute("title", "Drag to reorder");
		// Only ever a drag handle: a click on it (or the last click of a double
		// click) never reaches the header's hide handling.
		dragHandle.addEventListener("click", (event) => event.stopPropagation());
		dragHandle.addEventListener("dblclick", (event) => event.stopPropagation());
		dragHandle.addEventListener("dragstart", (event) => {
			event.stopPropagation();
			headerDragState.current = { axis, propertyId: node.propertyId, value: node.value };
			container.addClass("pivot-node__header--dragging");
		});
		dragHandle.addEventListener("dragend", () => {
			headerDragState.current = null;
			container.removeClass("pivot-node__header--dragging");
		});
	}

	// The arrow is its own click target, collapse-only. It's pinned to the
	// left edge (see .pivot-node__main) rather than sitting inline with the
	// centred label, because the label area does the much more destructive
	// collapse+hide — the two need to be hard to confuse. stopPropagation
	// keeps an arrow click from also reaching the card handler on the cell.
	const collapsed = isCollapsed(instance, key);
	const toggleEl = createToggle(collapsed);
	toggleEl.setAttribute("title", collapsed ? "Expand" : "Collapse (keeps this value visible)");
	toggleEl.addEventListener("click", (event) => {
		event.stopPropagation();
		onToggle();
	});
	header.appendChild(toggleEl);

	const titleClass = axis === "row" ? "kanban-view__swimlane-title" : "kanban-view__column-title";
	const countClass = axis === "row" ? "kanban-view__swimlane-count" : "kanban-view__column-count";

	// Label + count in their own flex-1 wrapper, left-aligned (as 5.2's
	// Kanban headers) independently of the arrow.
	const main = header.createDiv({ cls: "pivot-node__main" });
	if (node.propertyId) {
		const color = nodeColor(instance, node.propertyId, node.value);
		if (color) {
			const swatch = main.createSpan({ cls: "pivot-node__swatch" });
			swatch.style.backgroundColor = color;
		}
		main.createSpan({
			cls: `${titleClass} pivot-node__title`,
			text: displayLabel(instance, node.propertyId, node.value),
		});
	} else {
		main.createSpan({ cls: titleClass, text: "All tasks" });
	}
	// A blank "None" header under another level would carry a bare number with
	// nothing to say what it counts, once per parent: left off. (An inner
	// header is one with a parent — hide.here is only set for those.)
	const bareInnerNone = node.value === "None" && hide.here !== null;
	// Column counts read "(70)", as in 5.2's Kanban column headers.
	if (!bareInnerNone) {
		main.createSpan({ cls: countClass, text: axis === "row" ? String(node.count) : `(${node.count})` });
	}

	// The whole cell is the card: clicking it collapses *and* hides this
	// coordinate. Bound to `container` (the grid cell) rather than the inner
	// content row so the cell's padding counts too — a click landing just
	// outside the text shouldn't silently do nothing. On a touch screen a tap
	// only collapses, since hiding is too easy to trigger by accident mid-
	// scroll; hiding moves to the long-press menu, which a mouse gets on
	// right-click.
	if (node.propertyId) {
		const touch = instance.__pivotTouch === true;
		const hideHere = hide.here;
		container.setAttribute(
			"title",
			touch
				? "Tap to collapse; long-press for more"
				: hideHere
					? "Click to hide here; double-click to hide this value everywhere (Reset restores it)"
					: "Click to hide this value (Reset restores it)"
		);
		if (touch) {
			container.addEventListener("click", onToggle);
		} else if (!hideHere) {
			// Outermost: hiding here and everywhere are the same thing.
			container.addEventListener("click", hide.everywhere);
		} else {
			// A single click waits out the double-click window before hiding
			// here, so the second click of a double click can turn it into
			// hiding everywhere instead. (A re-render after the first click
			// would take the header away before the second could land.)
			let pending: number | null = null;
			container.addEventListener("click", (event) => {
				if (pending !== null) window.clearTimeout(pending);
				pending = null;
				if (event.detail >= 2) {
					hide.everywhere();
					return;
				}
				pending = window.setTimeout(() => {
					pending = null;
					hideHere();
				}, DOUBLE_CLICK_MS);
			});
		}
		const label = displayLabel(instance, node.propertyId, node.value) || node.value;
		onLongPress(container, (x, y) => showHeaderMenu(x, y, collapsed, label, onToggle, hide, fold));
		// Shown on hover at the header's leading edge (see styles.css): "<"
		// folds every column to the left, "^" every row above. A touch screen
		// has no hover, so there it's the long-press menu's last item instead.
		if (fold && !touch) {
			const button = container.createEl("button", { cls: `pivot-fold-button pivot-fold-button--${fold.axis}` });
			setIcon(button, fold.axis === "column" ? "chevron-left" : "chevron-up");
			button.setAttribute("title", fold.axis === "column" ? "Fold every column to the left" : "Fold every row above");
			button.addEventListener("click", (event) => {
				event.stopPropagation();
				fold.run();
			});
		}
	} else {
		container.addEventListener("click", onToggle);
	}

	if (node.propertyId) {
		// Where the dragged value goes relative to this header: the half the
		// pointer is in, along the way values run — so the last one can be
		// dropped after, which "before" alone could never reach.
		const direction = reorderDirection ?? (axis === "column" ? "horizontal" : "vertical");
		const clearMarks = () => container.removeClass("pivot-insert--before", "pivot-insert--after");
		container.addEventListener("dragover", (event) => {
			const dragged = headerDragState.current;
			if (!dragged || dragged.axis !== axis || dragged.propertyId !== node.propertyId) return;
			event.preventDefault();
			event.stopPropagation();
			if (dragged.value === node.value) return;
			const after = isAfterHalf(container, event, direction);
			container.toggleClass("pivot-insert--after", after);
			container.toggleClass("pivot-insert--before", !after);
			container.toggleClass("pivot-insert--vertical", direction === "vertical");
		});
		container.addEventListener("dragleave", clearMarks);
		container.addEventListener("drop", (event) => {
			const dragged = headerDragState.current;
			clearMarks();
			if (!dragged || dragged.axis !== axis || dragged.propertyId !== node.propertyId) return;
			event.preventDefault();
			event.stopPropagation();
			if (dragged.value === node.value) return;
			const currentOrder = valuesByProperty.get(node.propertyId) ?? [];
			const newOrder = reorderValue(currentOrder, dragged.value, node.value, isAfterHalf(container, event, direction));
			onReorder(axis, stripPropertyPrefix(node.propertyId), newOrder);
		});
	}
	return header;
}

/**
 * `hiddenAxis` is the axis whose index compaction hid: "row" under compact
 * cols, "column" under compact rows. The cell's label then names its
 * coordinates on that axis, and a drop never changes them — the card keeps
 * its own there and moves along the visible axis only. Coordinates the board
 * isn't showing can't be aimed at, so landing on some other row's list in the
 * right column shouldn't quietly re-file the card under that row too.
 */
function populateCell(
	instance: KanbanViewInstance,
	cell: HTMLElement,
	tasks: TaskInfo[],
	rowPath: PathSegment[],
	colPath: PathSegment[],
	dragState: DragState,
	onDrop: DropHandler,
	hiddenAxis?: "row" | "column"
): void {
	tintByPath(instance, cell, colPath, "kanban-view__swimlane-column--status-colored");
	const hiddenPath = hiddenAxis === "row" ? rowPath : hiddenAxis === "column" ? colPath : [];
	if (hiddenPath.length > 0) renderCompactLabel(instance, cell, hiddenPath);
	const tasksContainer = cell.createDiv({ cls: "kanban-view__tasks-container" });
	const buildCards = () => {
		for (const task of tasks) {
			const cardEl = renderTaskCard(instance, task);
			if (!cardEl) continue;
			tasksContainer.appendChild(cardEl);
			attachDragHandlers(cardEl, task, rowPath, colPath, dragState);
			attachChecklistOpener(instance.plugin.app, cardEl, task);
		}
	};
	const lazy = instance.__pivotLazyCards;
	if (lazy && tasks.length > 0) {
		// Roughly as tall as the cards it stands in for, so the board doesn't
		// jump as they arrive.
		tasksContainer.addClass("pivot-cell__pending");
		tasksContainer.style.minHeight = `${Math.min(tasks.length * 40, 600)}px`;
		lazy.observe(cell, () => {
			tasksContainer.removeClass("pivot-cell__pending");
			tasksContainer.style.minHeight = "";
			buildCards();
		});
	} else {
		buildCards();
	}
	if (tasks.length === 0) {
		tasksContainer.createDiv({ cls: "kanban-view__empty-cell", text: "No tasks" });
	}
	const target: DropTarget =
		hiddenAxis === "row"
			? alongAxis("column", colPath)
			: hiddenAxis === "column"
				? alongAxis("row", rowPath)
				: () => ({ rowPath, colPath });
	attachDropTarget(cell, target, dragState, onDrop);
	if (!instance.__pivotHideAddButton) attachAddTaskFooter(instance, cell, rowPath, colPath);
}

/** Builds the same "+" add-task affordance every native Kanban cell has, pre-filling every row+column property for this cell. */
function attachAddTaskFooter(
	instance: KanbanViewInstance,
	cell: HTMLElement,
	rowPath: PathSegment[],
	colPath: PathSegment[]
): void {
	if (!instance.plugin.openTaskCreationModal) return;
	const footer = cell.createDiv({ cls: "kanban-view__add-task-footer" });
	const button = footer.createEl("button", { cls: "kanban-view__add-task-button", text: "+" });
	button.addEventListener("click", () => {
		instance.plugin.openTaskCreationModal?.(buildPrePopulatedValues(instance, rowPath, colPath));
	});
}

function buildPrePopulatedValues(
	instance: KanbanViewInstance,
	rowPath: PathSegment[],
	colPath: PathSegment[]
): Partial<TaskInfo> & { customFrontmatter?: Record<string, unknown> } {
	// TaskCreationModal's prePopulatedValues type is
	// `Partial<TaskInfo> & { customFrontmatter?: Record<string, unknown> }`
	// — arbitrary/non-core fields go under customFrontmatter specifically,
	// NOT under a "customProperties" key (TaskInfo's own bag for *reading*
	// custom values back, unrelated to what task creation accepts).
	const values: Partial<TaskInfo> & { customFrontmatter?: Record<string, unknown> } = {};
	const listFields = new Set(["projects", "contexts", "tags"]);

	for (const segment of [...rowPath, ...colPath]) {
		if (segment.value === "None") continue;
		const clean = stripPropertyPrefix(segment.propertyId);
		const internalField = instance.plugin.fieldMapper?.lookupMappingKey?.(clean);
		if (internalField) {
			(values as Record<string, unknown>)[internalField] = listFields.has(internalField)
				? [segment.value]
				: segment.value;
		} else {
			values.customFrontmatter = { ...(values.customFrontmatter ?? {}), [clean]: segment.value };
		}
	}
	return values;
}

/** Tasks in `tasks` that also belong to every segment of `colPath` (path already reflects the exploded value per level). */
function intersectByPath(tasks: TaskInfo[], colPath: PathSegment[], instance: KanbanViewInstance): TaskInfo[] {
	let current = tasks;
	for (const segment of colPath) {
		current = current.filter((task) => readPropertyValues(instance, task, segment.propertyId).includes(segment.value));
	}
	return current;
}


// ---------------------------------------------------------------------------
// Drop write-back
// ---------------------------------------------------------------------------

/**
 * Given where a task was dragged from and to, writes every implicated row
 * and column property in one frontmatter edit. For a property whose current
 * value is an array (tags, projects, contexts, ...) we add/remove just the
 * one value that changed, leaving the rest of the array untouched.
 */
export async function applyPivotDrop(
	instance: KanbanViewInstance,
	task: TaskInfo,
	sourceRowPath: PathSegment[],
	sourceColPath: PathSegment[],
	targetRowPath: PathSegment[],
	targetColPath: PathSegment[]
): Promise<void> {
	type Change = { propertyId: string; sourceValue: string | null; targetValue: string };
	const changes: Change[] = [];

	const zip = (source: PathSegment[], target: PathSegment[]) => {
		for (let i = 0; i < target.length; i++) {
			const targetSeg = target[i];
			const sourceSeg = source[i];
			if (!sourceSeg || sourceSeg.value !== targetSeg.value) {
				changes.push({
					propertyId: targetSeg.propertyId,
					sourceValue: sourceSeg?.value ?? null,
					targetValue: targetSeg.value,
				});
			}
		}
	};
	zip(sourceRowPath, targetRowPath);
	zip(sourceColPath, targetColPath);
	if (changes.length === 0) return;

	const file = instance.plugin.app.vault.getAbstractFileByPath(task.path);
	if (!(file instanceof TFile)) return;

	await instance.plugin.app.fileManager.processFrontMatter(file, (fm: Record<string, unknown>) => {
		for (const change of changes) {
			const clean = stripPropertyPrefix(change.propertyId);
			const userField = instance.plugin.fieldMapper?.toUserField
				? instance.plugin.fieldMapper.toUserField(clean)
				: clean;
			const key = Object.prototype.hasOwnProperty.call(fm, userField) ? userField : clean;
			const current = fm[key];

			if (Array.isArray(current)) {
				const next = current.map((v) => String(v)).filter((v) => v !== change.sourceValue);
				if (change.targetValue !== "None" && !next.includes(change.targetValue)) {
					next.push(change.targetValue);
				}
				fm[key] = next;
			} else if (change.targetValue === "None") {
				delete fm[key];
			} else {
				fm[key] = change.targetValue;
			}
		}
	});
}
