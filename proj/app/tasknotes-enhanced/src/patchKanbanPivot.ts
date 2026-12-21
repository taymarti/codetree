import { around } from "monkey-around";
import { TFile } from "obsidian";
import type { EnumerationSpec, KanbanViewInstance, QuickFilterDef, TaskInfo } from "./types";
import { renderPivotGrid, applyPivotDrop, clampTextScale, HIDE_ADD_IN_COMPACT_KEY, TASK_LINK_KEY, readTaskLinkMode, PROJECT_LEVEL_KEY, readProjectLevelMode } from "./pivotGrid";

/**
 * Patches one live, genuine TaskNotes KanbanView instance (created through
 * TaskNotes' own registered factory — see main.ts) to render an N-level
 * row/column pivot grid instead of its normal flat swimlane/column board.
 *
 * We patch exactly one method, `render`. We let TaskNotes' own render() run
 * to completion first — it resolves the Bases query into real TaskInfo
 * objects (handling recurring-task materialization, subtasks, search, etc.)
 * and populates `this.currentVisibleTaskPaths` as a side effect — then we
 * throw away whatever flat grid it built into `boardEl` and replace it with
 * our own recursive pivot grid, built from that same resolved task list.
 * Every task card inside it is still a real, styled TaskNotes card (see
 * pivotGrid.ts's renderTaskCard) — only the *rendering* of the flat grid,
 * never the data resolution or card visuals, is discarded.
 *
 * This patch is applied to this one instance only (see main.ts) — the
 * shared KanbanView prototype, and therefore the stock "TaskNotes Kanban"
 * view, is never touched.
 */
export function patchKanbanInstanceForPivot(instance: KanbanViewInstance): () => void {
	const target = instance as unknown as Record<string, (...args: unknown[]) => unknown>;

	return around(target, {
		readViewOptions(next: (...args: unknown[]) => unknown) {
			return function (this: KanbanViewInstance, ...args: unknown[]) {
				const result = next.apply(this, args);
				this.__pivotRows = parsePropertyList(this.config?.get ? this.config.get("rows") : undefined);
				this.__pivotColumns = parsePropertyList(
					this.config?.get ? this.config.get("columns") : undefined
				);
				this.__pivotUltraCompact = this.config?.get ? this.config.get("ultraCompact") === true : false;
				this.__pivotVisibleProperties = parsePropertyList(
					this.config?.get ? this.config.get("visibleProperties") : undefined
				);
				this.__pivotColumnOrder = parseOrderMap(this.config?.get ? this.config.get("columnOrder") : undefined);
				this.__pivotRowOrder = parseOrderMap(this.config?.get ? this.config.get("rowOrder") : undefined);
				this.__pivotQuickFilters = parseQuickFilters(
					this.config?.get ? this.config.get("quickFilters") : undefined
				);
				this.__pivotActiveQuickFilters = parseStringSet(
					this.config?.get ? this.config.get("quickFilterActive") : undefined
				);
				this.__pivotExcludedCoordinates = parseStringSet(
					this.config?.get ? this.config.get("hiddenCoordinates") : undefined
				);
				this.__pivotExcludedPaths = parsePathList(this.config?.get ? this.config.get("hiddenPaths") : undefined);
				this.__pivotDisabledRowLevels = parseStringSet(
					this.config?.get ? this.config.get("disabledRowLevels") : undefined
				);
				this.__pivotDisabledColumnLevels = parseStringSet(
					this.config?.get ? this.config.get("disabledColumnLevels") : undefined
				);
				this.__pivotHideNoneCoordinates = this.config?.get
					? this.config.get("hideNoneCoordinates") === true
					: false;
				this.__pivotHideNoneOuterCoordinates = this.config?.get
					? this.config.get("hideNoneOuterCoordinates") === true
					: false;
				this.__pivotFitColumnWidth = this.config?.get
					? this.config.get("fitColumnWidth") === true
					: false;
				this.__pivotStackColumns = this.config?.get ? this.config.get("stackColumns") === true : false;
				this.__pivotStackRows = this.config?.get ? this.config.get("stackRows") === true : false;
				this.__pivotTextScale = clampTextScale(this.config?.get ? this.config.get("textScale") : undefined);
				this.__pivotFoldColumnsBefore = this.config?.get ? String(this.config.get("foldColumnsBefore") ?? "") : "";
				this.__pivotFoldRowsBefore = this.config?.get ? String(this.config.get("foldRowsBefore") ?? "") : "";
				// "Join lists" replaces TaskNotes' explodeListColumns (on by
				// default) with its negation, so it's off by default like every
				// other option. A view saved with explodeListColumns: false
				// before the switch still reads as joined until Join lists is set.
				const joinLists = this.config?.get ? this.config.get("joinLists") : undefined;
				const legacyExplode = this.config?.get ? this.config.get("explodeListColumns") : undefined;
				this.explodeListColumns = joinLists === undefined ? legacyExplode !== false : joinLists !== true;
				this.__pivotListLayout = this.config?.get ? this.config.get("listLayout") === true : false;
				this.__pivotCompactRowCells = this.config?.get
					? this.config.get("compactEmptyRowCells") === true
					: false;
				this.__pivotCompactColumnCells = this.config?.get
					? this.config.get("compactEmptyColumnCells") === true
					: false;
				// Hidden under Compact cols unless Hide [+] has been clicked there;
				// otherwise as set (see HIDE_ADD_IN_COMPACT_KEY).
				const hideAddButton = this.config?.get ? this.config.get("hideAddButton") === true : false;
				const setUnderCompact = this.config?.get ? Boolean(this.config.get(HIDE_ADD_IN_COMPACT_KEY)) : false;
				this.__pivotHideAddButton = this.__pivotCompactColumnCells && !setUnderCompact ? true : hideAddButton;
				this.__pivotShowArchived = this.config?.get ? this.config.get("showArchived") === true : false;
				this.__pivotShowDone = this.config?.get ? this.config.get("showDone") === true : false;
				this.__pivotHideProjects = this.config?.get ? this.config.get("hideProjects") === true : false;
				this.__pivotShowOnlyProjects = this.config?.get ? this.config.get("showOnlyProjects") === true : false;
				this.__pivotHideFuture = this.config?.get ? this.config.get("hideFuture") === true : false;
				this.__pivotShowProjects = this.config?.get ? this.config.get("showProjects") === true : false;
				this.__pivotShowTasks = this.config?.get ? this.config.get("showTasks") === true : false;
				this.__pivotTaskLinkMode = readTaskLinkMode(this.config?.get ? this.config.get(TASK_LINK_KEY) : undefined);
				this.__pivotProjectLevelMode = readProjectLevelMode(this.config?.get ? this.config.get(PROJECT_LEVEL_KEY) : undefined);
				// A text option, so accept the value typed by hand as well as the boolean the button writes.
				const transposed = this.config?.get ? this.config.get("transposed") : undefined;
				this.__pivotTransposed = transposed === true || transposed === "true";
				return result;
			};
		},

		// TaskNotes' own getVisibleProperties() reads the Bases Properties
		// toolbar via config.getOrder() (confirmed working — it correctly
		// reflects live toggles), but its OWN conversion from raw Bases
		// property ids ("note.status", "note.blockedBy", "file.tasks", ...)
		// into the plain names createTaskCard expects is lossy: it silently
		// drops anything it doesn't specifically recognize ("file.folder"
		// vanished entirely) and mismaps "note.blockedBy" to "blocked" (a
		// genuinely different property — task.isBlocked vs task.blockedBy).
		// So we do the conversion ourselves from getOrder(). The general
		// rule is simple — strip "note." (frontmatter fields), leave
		// "file."/"formula." prefixes alone — plus one known special case:
		// "file.tasks" must become the literal string "checklistProgress"
		// for the subtask checklist-progress renderer to trigger at all; it
		// isn't a real frontmatter/file property, just an internal name.
		// "Visible card properties" remains a manual escape hatch if
		// getOrder() is ever empty.
		getVisibleProperties(next: (...args: unknown[]) => unknown) {
			return function (this: KanbanViewInstance, ...args: unknown[]) {
				if (this.__pivotUltraCompact) return [];
				if (this.__pivotVisibleProperties && this.__pivotVisibleProperties.length > 0) {
					return this.__pivotVisibleProperties;
				}
				const order = this.config?.getOrder ? this.config.getOrder() : undefined;
				if (Array.isArray(order) && order.length > 0) {
					return order.map((rawId) => {
						const id = String(rawId);
						if (id === "file.tasks") return "checklistProgress";
						return id.startsWith("note.") ? id.slice(5) : id;
					});
				}
				return next.apply(this, args);
			};
		},

		// setCurrentVisibleTaskPaths(tasks) runs on every render() call with
		// the fully Bases-enriched TaskInfo objects (each carrying a
		// `basesData` getter that resolves Bases-native properties like
		// "file.name"/"file.tags") — *before* render()'s groupBy check can
		// bail out early. Since our .base view has no groupBy configured
		// (we don't use it — see main.ts), that bailout always fires, so
		// taskInfoCache (only populated further down, past the bailout)
		// never actually gets filled. This is the one place we're
		// guaranteed to see the enriched objects regardless.
		setCurrentVisibleTaskPaths(next: (...args: unknown[]) => unknown) {
			return function (this: KanbanViewInstance, ...args: unknown[]) {
				const tasks = args[0];
				if (Array.isArray(tasks)) {
					this.__pivotEnrichedTasks = new Map(
						(tasks as TaskInfo[]).map((task) => [task.path, task])
					);
				}
				return next.apply(this, args);
			};
		},

		// --- TaskNotes 5.2 compatibility ------------------------------------
		// The stock Kanban view grew a few board-level features in 5.2 that
		// fight the pivot. Each of these is harmless on the 5.0 beta, which
		// either lacks the method or has a no-op version of it.

		// 5.2 adds a column navigator above the board. The pivot has its own
		// headers, so drop the navigator (updateColumnNavigator then no-ops).
		setupContainer(next: (...args: unknown[]) => unknown) {
			return function (this: KanbanViewInstance, ...args: unknown[]) {
				const result = next.apply(this, args);
				this.columnNav?.remove();
				this.columnNav = null;
				this.columnSelect = null;
				this.previousColumn = null;
				this.nextColumn = null;
				return result;
			};
		},

		// 5.2 adds capture-phase dragover listeners on the board that force
		// dropEffect "none" outside stock columns (blocking drops on pivot row
		// and column headers) and draw stock drop markers in pivot cells. The
		// beta's version was a no-op; keep it one.
		registerBoardListeners() {
			return function () {};
		},

		// On every render and resize, 5.2 sets each
		// .kanban-view__column-header-cell to a single column width, which
		// breaks the pivot's headers that span several columns.
		updateBoardLayout() {
			return function () {};
		},
		updateColumnNavigator() {
			return function () {};
		},
		// ---------------------------------------------------------------------

		render(next: (...args: unknown[]) => unknown) {
			return async function (this: KanbanViewInstance, ...args: unknown[]) {
				// 5.2 defers renders while a card or column is being dragged
				// (pendingRender, replayed on dragend). Leave that to the stock
				// render: rebuilding the pivot mid-drag would detach the
				// dragged card, and dragend would never clean up after it.
				if (this.draggedTaskPath || this.structureDragActive || this.touchDragActive) {
					return next.apply(this, args);
				}
				// Let TaskNotes fully resolve the Bases query (recurring
				// instances, subtasks, search filter, ...) and build its own
				// flat grid — wasted DOM work, but detached-cheap, and it's
				// the only reliable way to get the resolved task list without
				// vendoring TaskNotes' Bases data-adapter logic. render() awaits
				// internally, so the browser could paint that flat grid before
				// we replace it; hide it for the swap to avoid a visible flash.
				const board = this.boardEl;
				// The stock render empties the board, taking the pivot's scroll
				// pane with it; remember where it was so renderPivotGrid can put
				// it back (otherwise a delete or any full refresh jumps to 0,0).
				const pane = board?.querySelector<HTMLElement>(":scope > .pivot-scroll");
				if (pane) this.__pivotSavedScroll = { left: pane.scrollLeft, top: pane.scrollTop };
				if (board) board.style.visibility = "hidden";
				await next.apply(this, args);

				if (!this.boardEl) return;
				await loadEnumerations(this);
				// Unloaded meanwhile (TaskNotes nulls boardEl): an option changed,
				// and the view Obsidian rebuilt in its place renders the board.
				const boardEl = this.boardEl;
				if (!boardEl) return;
				const tasks = resolveVisibleTasks(this);
				renderPivotGrid(
					this,
					tasks,
					boardEl,
					(task, srcRow, srcCol, tgtRow, tgtCol) => {
						// 5.2: tells dragend the drop landed, so it doesn't play
						// the "card returned" animation or restore the
						// pre-drag scroll position.
						this.taskDropAccepted = true;
						void applyPivotDrop(this, task, srcRow, srcCol, tgtRow, tgtCol);
					},
					(axis, propertyId, newOrder) => savePivotColumnOrder(this, axis, propertyId, newOrder),
					(label) => toggleQuickFilter(this, label),
					(axis, propertyId) => toggleAxisLevel(this, axis, propertyId),
					(axis, newOrder) => saveLevelOrder(this, axis, newOrder)
				);
				boardEl.style.visibility = "";
			};
		},
	});
}

/**
 * Resolves the "enumerations" option into __pivotEnumerations. Accepts the
 * JSON inline or, for anything big enough to be worth maintaining properly,
 * a vault path to a .json file — loaded here in render() since it's the one
 * place we can await; the in-place re-renders (collapse, hide, reset) reuse
 * what this last resolved.
 */
async function loadEnumerations(instance: KanbanViewInstance): Promise<void> {
	const raw = instance.config?.get ? instance.config.get("enumerations") : undefined;
	const source = typeof raw === "string" ? raw.trim() : "";
	if (source.length === 0) {
		instance.__pivotEnumerations = {};
		return;
	}

	let text = source;
	if (!source.startsWith("{")) {
		const file = instance.plugin.app.vault.getAbstractFileByPath(source);
		if (!(file instanceof TFile)) {
			console.warn(`[tasknotes-enhanced] Enumerations file not found: ${source}`);
			instance.__pivotEnumerations = {};
			return;
		}
		text = await instance.plugin.app.vault.cachedRead(file);
	}
	instance.__pivotEnumerations = parseEnumerations(text);
}

/** Also read by the task-folder organizer (organizer.ts) to create folders ahead of time. */
export function parseEnumerations(text: string): EnumerationSpec {
	let parsed: unknown;
	try {
		parsed = JSON.parse(text);
	} catch (error) {
		console.warn("[tasknotes-enhanced] Enumerations are not valid JSON", error);
		return {};
	}
	if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};

	const spec: EnumerationSpec = {};
	for (const [property, entry] of Object.entries(parsed as Record<string, unknown>)) {
		if (Array.isArray(entry)) {
			spec[property] = entry.map(String);
		} else if (entry && typeof entry === "object") {
			const byParent: Record<string, string[]> = {};
			for (const [parentValue, values] of Object.entries(entry as Record<string, unknown>)) {
				if (Array.isArray(values)) byParent[parentValue] = values.map(String);
			}
			spec[property] = byParent;
		}
	}
	return spec;
}

function parseOrderMap(raw: unknown): Record<string, string[]> {
	if (typeof raw !== "string" || raw.trim().length === 0) return {};
	try {
		const parsed = JSON.parse(raw);
		if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
			const result: Record<string, string[]> = {};
			for (const [key, value] of Object.entries(parsed as Record<string, unknown>)) {
				if (Array.isArray(value)) result[key] = value.map(String);
			}
			return result;
		}
	} catch {
		// Malformed JSON — treat as no saved order.
	}
	return {};
}

/** Persists a per-property drag-reorder result and asks the view to re-render with it. */
export function savePivotColumnOrder(
	instance: KanbanViewInstance,
	axis: "row" | "column",
	propertyId: string,
	order: string[]
): void {
	const key = axis === "row" ? "rowOrder" : "columnOrder";
	const current = axis === "row" ? (instance.__pivotRowOrder ?? {}) : (instance.__pivotColumnOrder ?? {});
	const updated = { ...current, [propertyId]: order };
	if (axis === "row") instance.__pivotRowOrder = updated;
	else instance.__pivotColumnOrder = updated;
	instance.config?.set(key, JSON.stringify(updated));
	void instance.render?.();
}

const QUICK_FILTER_OPERATOR_ALIASES: Record<string, QuickFilterDef["operator"]> = {
	"=": "=",
	"==": "=",
	equals: "=",
	"!=": "!=",
	notequals: "!=",
	isempty: "isEmpty",
	"is empty": "isEmpty",
	isnotempty: "isNotEmpty",
	"is not empty": "isNotEmpty",
	"!isempty": "isNotEmpty",
	contains: "contains",
	notcontains: "notContains",
	"not contains": "notContains",
	"does not contain": "notContains",
	"!contains": "notContains",
};

function parseQuickFilters(raw: unknown): QuickFilterDef[] {
	if (!Array.isArray(raw)) return [];
	const defs: QuickFilterDef[] = [];
	for (const entry of raw) {
		const parts = String(entry).split("|").map((s) => s.trim());
		const [label, property, rawOperator, value] = parts;
		if (!label || !property) continue;
		const operator = QUICK_FILTER_OPERATOR_ALIASES[(rawOperator ?? "=").toLowerCase()];
		if (!operator) continue;
		defs.push({ label, property, operator, value });
	}
	return defs;
}

/** Parses a JSON-encoded array of strings (as persisted via config.set) into a Set. */
function parseStringSet(raw: unknown): Set<string> {
	if (typeof raw !== "string" || raw.trim().length === 0) return new Set();
	try {
		const parsed = JSON.parse(raw);
		if (Array.isArray(parsed)) return new Set(parsed.map(String));
	} catch {
		// Malformed JSON — treat as empty.
	}
	return new Set();
}

/** Parses the JSON-encoded hidden paths: an array of [[property, value], ...] lists. */
function parsePathList(raw: unknown): { propertyId: string; value: string }[][] {
	if (typeof raw !== "string" || raw.trim().length === 0) return [];
	try {
		const parsed = JSON.parse(raw);
		if (!Array.isArray(parsed)) return [];
		return parsed
			.filter((path): path is unknown[] => Array.isArray(path) && path.length > 0)
			.map((path) =>
				path
					.filter((segment): segment is unknown[] => Array.isArray(segment) && segment.length === 2)
					.map(([propertyId, value]) => ({ propertyId: String(propertyId), value: String(value) }))
			)
			.filter((path) => path.length > 0);
	} catch {
		// Malformed JSON — treat as nothing hidden.
		return [];
	}
}

/** Toggles one quick filter's active state, persists it, and re-renders. */
function toggleQuickFilter(instance: KanbanViewInstance, label: string): void {
	const active = new Set(instance.__pivotActiveQuickFilters ?? []);
	if (active.has(label)) active.delete(label);
	else active.add(label);
	instance.__pivotActiveQuickFilters = active;
	instance.config?.set("quickFilterActive", JSON.stringify([...active]));
	void instance.render?.();
}

/** Toggles one row/column level in or out of the effective hierarchy, persists it, and re-renders. */
function toggleAxisLevel(instance: KanbanViewInstance, axis: "row" | "column", propertyId: string): void {
	const key = axis === "row" ? "disabledRowLevels" : "disabledColumnLevels";
	const current =
		axis === "row" ? (instance.__pivotDisabledRowLevels ?? new Set()) : (instance.__pivotDisabledColumnLevels ?? new Set());
	const updated = new Set(current);
	if (updated.has(propertyId)) updated.delete(propertyId);
	else updated.add(propertyId);
	if (axis === "row") instance.__pivotDisabledRowLevels = updated;
	else instance.__pivotDisabledColumnLevels = updated;
	instance.config?.set(key, JSON.stringify([...updated]));
	void instance.render?.();
}

/**
 * Permanently reorders the rows/columns hierarchy itself — writes straight
 * back to the same "rows"/"columns" option the .base file's config stores,
 * same as if the property list had been retyped in that order. Distinct
 * from savePivotColumnOrder, which reorders *values* within one level.
 */
function saveLevelOrder(instance: KanbanViewInstance, axis: "row" | "column", newOrder: string[]): void {
	const key = axis === "row" ? "rows" : "columns";
	if (axis === "row") instance.__pivotRows = newOrder;
	else instance.__pivotColumns = newOrder;
	instance.config?.set(key, newOrder);
	void instance.render?.();
}

function parsePropertyList(raw: unknown): string[] {
	// "multitext" options return a real string[]. Also accept a plain
	// comma-separated string for anyone who typed it directly into the .base
	// file's YAML by hand.
	if (Array.isArray(raw)) {
		return raw.map((s) => String(s).trim()).filter((s) => s.length > 0);
	}
	if (typeof raw === "string") {
		return raw
			.split(",")
			.map((s) => s.trim())
			.filter((s) => s.length > 0);
	}
	return [];
}

function resolveVisibleTasks(instance: KanbanViewInstance): TaskInfo[] {
	// Preference order: __pivotEnrichedTasks (captured pre-bailout, always
	// populated) > taskInfoCache (populated post-bailout, only when a
	// groupBy happens to be configured) > cacheManager's plain vault-cache
	// object (missing Bases-side enrichment, e.g. task.basesData).
	const cacheManager = instance.plugin.cacheManager;
	const tasks: TaskInfo[] = [];
	for (const path of instance.currentVisibleTaskPaths) {
		const task =
			instance.__pivotEnrichedTasks?.get(path) ??
			instance.taskInfoCache.get(path) ??
			cacheManager?.getCachedTaskInfoSync?.(path);
		if (task) tasks.push(enrichTaskWithFileProperties(instance, task));
	}
	return tasks;
}

/**
 * TaskCard resolves "file.*" properties (file.basename, file.ctime, ...) via
 * a live `task.basesData.getValue(id)` call into Bases' own query-result
 * entry. That works for some properties (file.name) but not others in our
 * flow — plausibly because our card creation happens as a second, separate
 * call after TaskNotes' own render() has already returned, not inline with
 * it the way native rendering does, and whatever backs basesData isn't
 * guaranteed to still be fully valid at that point. Rather than depend on
 * that, we compute these directly from the real TFile (always reliable, no
 * Bases involvement) and inject them into task.customProperties, which
 * getTaskCardPropertyValue() checks *before* ever reaching basesData.
 * Existing customProperties entries win if already present.
 */
function enrichTaskWithFileProperties(instance: KanbanViewInstance, task: TaskInfo): TaskInfo {
	const file = instance.plugin.app.vault.getAbstractFileByPath(task.path);
	if (!(file instanceof TFile)) return task;

	const fileProperties: Record<string, unknown> = {
		"file.name": file.name,
		"file.basename": file.basename,
		"file.extension": file.extension,
		"file.path": file.path,
		"file.folder": file.parent?.path ?? "",
		"file.size": file.stat.size,
		// Generic property rendering has no built-in date formatting, so a
		// raw epoch-ms number would otherwise render as e.g. "1790205388175".
		"file.ctime": new Date(file.stat.ctime).toLocaleString(),
		"file.mtime": new Date(file.stat.mtime).toLocaleString(),
	};

	task.customProperties = { ...fileProperties, ...(task.customProperties ?? {}) };
	return task;
}
