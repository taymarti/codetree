/**
 * Minimal local types. We deliberately don't vendor TaskNotes' real types.ts —
 * we only need the shape of what our patches actually touch.
 */

/** The Bases view type this plugin registers (see main.ts). */
export const PIVOT_VIEW_TYPE = "tasknotesPivot";

export interface TaskInfo {
	path: string;
	title: string;
	status: string;
	priority: string;
	// Set by TaskNotes from the configured archive tag.
	archived?: boolean;
	tags?: string[];
	customProperties?: Record<string, unknown>;
	[key: string]: unknown;
}

export interface StatusConfig {
	value: string;
	label: string;
	color: string;
	icon?: string;
}

export interface PriorityConfig {
	value: string;
	label: string;
	color: string;
	weight: number;
}

export interface StatusManagerLike {
	getStatusConfig(value: string): StatusConfig | undefined;
	getStatusOrder(value: string): number;
	getAllStatuses(): StatusConfig[];
	isCompletedStatus?(value: string): boolean;
}

export interface PriorityManagerLike {
	getPriorityConfig(value: string): PriorityConfig | undefined;
	getPriorityWeight(value: string): number;
	getAllPriorities(): PriorityConfig[];
}

/**
 * The subset of TaskNotes' real (unvendored) Bases KanbanView instance that
 * our patches read, override, or call through to. This is NOT a
 * reimplementation — at runtime `this` is always the genuine, live TaskNotes
 * KanbanView instance, created through TaskNotes' own registered factory.
 * Every method we don't list here is still present and still runs exactly
 * as TaskNotes wrote it; we just don't have (or want) full types for it.
 */
export interface KanbanViewInstance {
	plugin: {
		app: import("obsidian").App;
		fieldMapper?: {
			toUserField(field: string): string;
			lookupMappingKey?(userField: string): string | null;
		};
		statusManager?: StatusManagerLike;
		priorityManager?: PriorityManagerLike;
		cacheManager?: {
			getCachedTaskInfoSync?(path: string): TaskInfo | null;
			getTaskInfo(path: string): TaskInfo | null | Promise<TaskInfo | null>;
		};
		// TaskNotes' index of which tasks some other task names in its
		// "projects" field — the same one that puts the folder icon on a card.
		projectSubtasksService?: {
			isTaskUsedAsProjectSync?(path: string): boolean;
		};
		openTaskCreationModal?(
			prePopulatedValues?: Partial<TaskInfo> & { customFrontmatter?: Record<string, unknown> }
		): void;
	};
	config?: {
		// The view's name, as listed in Bases' view menu.
		name?: string;
		get(key: string): unknown;
		getOrder?(): string[];
		set(key: string, value: unknown): void;
	};
	// The QueryController Obsidian hands the view factory: Obsidian's BasesView
	// base class keeps it as queryController, TaskNotes keeps its own copy as
	// basesController. Left as unknown because none of it is public API — see
	// the view switcher in pivotGrid.ts.
	queryController?: unknown;
	basesController?: unknown;
	boardEl: HTMLElement | null;
	// TaskNotes 5.2 stock Kanban state the pivot reads or resets (absent on
	// the 5.0 beta). See the 5.2 compatibility patches in patchKanbanPivot.ts.
	columnNav?: HTMLElement | null;
	columnSelect?: HTMLElement | null;
	previousColumn?: HTMLElement | null;
	nextColumn?: HTMLElement | null;
	draggedTaskPath?: string | null;
	structureDragActive?: boolean;
	touchDragActive?: boolean;
	taskDropAccepted?: boolean;
	currentVisibleTaskPaths: Set<string>;
	// Populated as a side effect of TaskNotes' own (wasted, discarded) flat
	// render pass with the same Bases-enriched TaskInfo objects native card
	// rendering uses — richer than cacheManager's plain vault-cache lookup.
	// Only reaches this if render() gets past its groupBy check, though —
	// see __pivotEnrichedTasks for the version that doesn't depend on that.
	taskInfoCache: Map<string, TaskInfo>;

	// Fields TaskNotes' own (unpatched) readViewOptions() already populates
	// from the option keys we keep declared in registerBasesView — we read
	// these directly rather than re-parsing config ourselves, for free reuse.
	columnWidth?: number;
	maxSwimlaneHeight?: number;
	hideEmptyColumns?: boolean;
	hideEmptySwimLanes?: boolean;
	pinnedColumns?: string[];
	explodeListColumns?: boolean;

	render?(): Promise<void>;
	createRenderedTaskWrapper?(task: TaskInfo): HTMLElement;
	getVisibleProperties?(): string[];

	// Extra state our patch attaches to the instance (own property, doesn't
	// touch TaskNotes' class shape at all).
	__pivotRows?: string[];
	__pivotColumns?: string[];
	__pivotCollapsedPaths?: Set<string>;
	__pivotUltraCompact?: boolean;
	__pivotVisibleProperties?: string[];
	__pivotEnrichedTasks?: Map<string, TaskInfo>;
	// Persisted manual drag-to-reorder order, keyed by clean property id
	// (e.g. "focus", "status") — one global order list per property,
	// applied wherever it's used as a row/column level, mirroring how
	// TaskNotes' own columnOrder/swimLaneOrder worked before we replaced
	// single-property groupBy/swimLane with arbitrary row/column lists.
	__pivotColumnOrder?: Record<string, string[]>;
	__pivotRowOrder?: Record<string, string[]>;
	// Predefined toggleable filters (independent of Bases' own filters:
	// YAML, which we can't dynamically rewrite at runtime) and which of
	// their labels are currently active, ANDed together.
	__pivotQuickFilters?: QuickFilterDef[];
	__pivotActiveQuickFilters?: Set<string>;
	// Row/column levels toggled OFF — the "effective" hierarchy skips them
	// entirely (remaining levels collapse up), rather than just hiding them
	// visually. Keyed by the clean property id, same as columnOrder/rowOrder.
	__pivotDisabledRowLevels?: Set<string>;
	__pivotDisabledColumnLevels?: Set<string>;
	// When on, empty cells within a row (or column) are dropped entirely and
	// the remaining cells shift to fill the gap, saving space at the cost of
	// no longer lining up with the shared column headers (row compaction) or
	// row sidebar (column compaction).
	__pivotCompactRowCells?: boolean;
	__pivotCompactColumnCells?: boolean;
	// Coordinates (clean property id + value, e.g. "status|done") selected by
	// clicking a row/column card — every task carrying that value for that
	// property is hidden from the whole grid, on both axes. Persisted, so a
	// selection survives reopening the view; each one is listed back as a
	// chip in the top bar to click off individually, and Reset clears them
	// all at once.
	__pivotExcludedCoordinates?: Set<string>;
	// Hidden *here* rather than everywhere: a full coordinate path (clean
	// property ids), e.g. status=Project › action=Work, hiding the tasks that
	// sit at that path — Work under Project — and leaving Work under Task
	// alone. Set by a single click on a nested header; a double click hides
	// the value everywhere (__pivotExcludedCoordinates). Persisted the same way.
	__pivotExcludedPaths?: { propertyId: string; value: string }[][];
	// The "Mask None" option: hides every coordinate whose value is "None",
	// on every effective row/column level at once — the same result as
	// clicking each of those headers by hand. Persisted (unlike
	// __pivotExcludedCoordinates) since it's a standing view preference.
	__pivotHideNoneCoordinates?: boolean;
	// "Mask None (L1)": the same mask, but only on the outermost effective
	// level of each axis — a "None" at any deeper level still shows.
	__pivotHideNoneOuterCoordinates?: boolean;
	// "Fit columns": size each column to whatever it's actually showing right
	// now (capped at columnWidth) instead of giving every column the same
	// fixed width — empty and near-empty columns then cost almost nothing.
	__pivotFitColumnWidth?: boolean;
	// "Stack": render one pivot table per outermost column value, stacked
	// vertically, instead of one table carrying every value side by side —
	// trading a very wide board for a taller one.
	__pivotStackColumns?: boolean;
	// Text size on cards and headers, as a percentage (100 = as TaskNotes draws it).
	__pivotTextScale?: number;
	// Its row counterpart ("Stack rows →"): one table per outer row value, side
	// by side, each with its own column headers. Rows split inside columns
	// when both are on.
	__pivotStackRows?: boolean;
	// Fold anchors: the path key (see pathKey in pivotGrid.ts) of the column
	// or row header everything before which is folded away into one strip —
	// a view convenience only, the folded tasks aren't filtered. Empty for
	// none. Persisted, so a fold survives reopening the view.
	__pivotFoldColumnsBefore?: string;
	__pivotFoldRowsBefore?: string;
	// Worked out fresh on every render (see renderPivotGrid): where the folds
	// fall in the board-wide order, so every table — stacked, transposed,
	// missing the anchor row itself — folds the same stretch.
	__pivotFold?: FoldContext;
	// Task-visibility options: archived and done tasks stay out of the board
	// unless "Show Archived" / "Show Done" is on, "Hide projects" drops every
	// task that has at least one subtask, and "Show only projects" keeps only
	// those, top-level or directly under an initiative.
	__pivotShowArchived?: boolean;
	__pivotShowDone?: boolean;
	__pivotHideProjects?: boolean;
	__pivotShowOnlyProjects?: boolean;
	__pivotShowProjects?: boolean;
	__pivotShowTasks?: boolean;
	__pivotTaskLinkMode?: "all" | "linked" | "unlinked";
	__pivotProjectLevelMode?: "all" | "top" | "intermediate";
	// Scroll pane position captured just before a full re-render.
	__pivotSavedScroll?: { left: number; top: number };
	__pivotHideFuture?: boolean;
	// True while rows and columns are swapped relative to how they were
	// configured. Transpose is a toggle, so Reset can swap them back.
	__pivotTransposed?: boolean;
	// Re-measure the frozen header offsets (see freezeBands in pivotGrid.ts):
	// the observer on header resizes, the relayout on board scrolls. Both are
	// replaced on every render.
	__pivotStickyObserver?: ResizeObserver;
	__pivotRelayout?: () => void;
	// "List": nested sections instead of a grid (persisted, like any option).
	__pivotListLayout?: boolean;
	// "Hide [+]" as it applies right now: no add-task button under each list.
	// On under Compact cols unless Hide [+] was clicked there (see
	// HIDE_ADD_IN_COMPACT_KEY in pivotGrid.ts).
	__pivotHideAddButton?: boolean;
	// Worked out fresh on every render (see renderPivotGrid): a touch screen
	// changes how taps behave, a phone-sized window changes the layout.
	__pivotTouch?: boolean;
	__pivotPhone?: boolean;
	// Phone-only: builds each cell's cards once it nears the screen, rather
	// than all up front. Replaced on every render.
	__pivotLazyObserver?: IntersectionObserver;
	__pivotLazyCards?: { observe(cell: HTMLElement, render: () => void): void };
	__pivotEnumerations?: EnumerationSpec;
}

/**
 * Declared row/column values, so a value with no tasks right now still gets a
 * bucket (and so a drop target) whenever hide-empty is off — the same service
 * statusManager/priorityManager already provide for their own enums.
 *
 * Keyed by clean property id. A plain array declares values unconditionally;
 * a nested object restricts them by the value of the *immediately preceding*
 * level, which keeps a deep hierarchy from multiplying out: "item" is keyed
 * by "action" value, so Work's items are written once rather than repeated
 * under every status that allows Work.
 *
 * In a nested object, the "" key declares the values for when the property
 * has no outer level at all — it's the outermost level shown, e.g. "focus"
 * once "domain" is toggled off. It can't sit beside the object as a plain
 * array, since a second "focus" key would overwrite the first.
 *
 *   {
 *     "status": ["Capture", "Project", "Task"],
 *     "action": { "Project": ["Work", "Attend"], "Task": ["Errands"] },
 *     "item":   { "": ["Research", "Planning", "Groceries"], "Work": ["Research", "Planning"] }
 *   }
 */
export type EnumerationSpec = Record<string, string[] | Record<string, string[]>>;

/**
 * The folds for one render, worked out once over the whole board. Rows are
 * built per table (so hide-empty can drop what one table lacks), which means a
 * table can be missing the very row a fold is anchored to; folding by
 * position in the board-wide order instead still folds the same stretch there.
 */
export interface FoldContext {
	// Every row's position (by its path key) in the board-wide row order.
	rowOrder: Map<string, number>;
	// The anchor row's position and path; -1 / [] with no row fold.
	rowAnchorIndex: number;
	rowAnchorPath: { propertyId: string; value: string }[];
	// Tasks in the rows left unfolded, or null with no row fold: the columns
	// are built from these, so hide-empty and the rest see only what's shown.
	rowTasks: Set<TaskInfo> | null;
	// Likewise the tasks in the columns left unfolded, for building rows.
	columnTasks: Set<TaskInfo> | null;
	// Every column header's leaf span (by its path key) in the board-wide
	// column order, and where the column fold starts; 0 with no column fold.
	columnOrder: Map<string, { start: number; end: number }>;
	columnAnchorStart: number;
}

export interface QuickFilterDef {
	label: string;
	property: string;
	operator: "=" | "!=" | "isEmpty" | "isNotEmpty" | "contains" | "notContains";
	value?: string;
}
