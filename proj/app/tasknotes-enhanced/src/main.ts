import { App, Notice, Plugin, PluginSettingTab, Setting, TFile, normalizePath, requireApiVersion } from "obsidian";
import type { BasesView, BasesViewFactory } from "obsidian";
import { patchKanbanInstanceForPivot } from "./patchKanbanPivot";
import { PIVOT_VIEW_TYPE } from "./types";
import {
	DEFAULT_FOLDER_SETTINGS,
	FolderPreviewModal,
	applyPlan,
	isUnder,
	loadFolderRules,
	parentOf,
	parseException,
	planMoves,
	pruneEmpty,
	taskNotesSettings,
	taskState,
	undoMoves,
} from "./organizer";
import type { FolderSettings, PlannedMove } from "./organizer";

import {
	CleanupPreviewModal,
	DEFAULT_DELETE_SETTINGS,
	deleteReady,
	isRetained,
	planCleanup,
	runCleanup,
	stampArchived,
	toggleRetain,
} from "./archiveCleanup";
import type { DeleteSettings } from "./archiveCleanup";

import { installDetailsToolbar } from "./detailsToolbar";
import { installStatusShortcut } from "./statusShortcut";

interface EnhancedSettings {
	// Where task notes are filed (see organizer.ts).
	folders: FolderSettings;
	// Which archived tasks are deleted, and when (see archiveCleanup.ts).
	deletion: DeleteSettings;
	// A formatting toolbar above TaskNotes' task details editor (see detailsToolbar.ts).
	detailsToolbar: boolean;
	// Ctrl/Cmd+click on a card's status dot marks the task done (see statusShortcut.ts).
	statusDoneShortcut: boolean;
}

const DEFAULT_SETTINGS: EnhancedSettings = {
	folders: { ...DEFAULT_FOLDER_SETTINGS },
	deletion: { ...DEFAULT_DELETE_SETTINGS },
	detailsToolbar: true,
	statusDoneShortcut: true,
};

/** Per device like automatic filing, and for the same reason. */
const AUTO_DELETE_KEY = "tasknotes-enhanced-auto-delete";

/** How often a device with deletion on checks for archived tasks ready to delete. */
const CLEANUP_INTERVAL_MS = 30 * 60 * 1000;

/**
 * Per device, not in data.json: the vault syncs between devices, and two of
 * them moving the same notes at once would fight. On by choice, one device.
 */
const AUTO_ORGANIZE_KEY = "tasknotes-enhanced-auto-organize";

/** How long a changed note is left alone before it's filed, so TaskNotes' own writes settle first. */
const AUTO_ORGANIZE_DELAY_MS = 2000;

const STOCK_KANBAN_VIEW_ID = "tasknotesKanban";

const KANBAN_CARD_LAYOUT_OPTIONS: Record<string, string> = {
	default: "Default",
	compact: "Compact",
};

const EXPANDED_RELATIONSHIP_FILTER_MODE_OPTIONS: Record<string, string> = {
	inherit: "Inherit",
	"show-all": "Show all",
};

type BasesViewRegistrationLike = {
	factory: BasesViewFactory;
};

type ObsidianInternalPlugins = {
	getEnabledPluginById?: (id: string) => {
		registrations?: Record<string, BasesViewRegistrationLike>;
	} | null;
};

type AppWithInternalPlugins = {
	internalPlugins?: ObsidianInternalPlugins;
};

export default class TaskNotesEnhancedPlugin extends Plugin {
	settings: EnhancedSettings = { ...DEFAULT_SETTINGS };
	// The last organize run's moves, for "Undo". Kept for this session only.
	private lastMoves: { moves: PlannedMove[]; root: string; keepEmpty: boolean } | null = null;
	private pendingAutoMoves = new Map<TFile, number>();

	async onload(): Promise<void> {
		if (!requireApiVersion("1.10.1")) {
			console.warn("[tasknotes-enhanced] Requires Obsidian 1.10.1+ for the public Bases API.");
			return;
		}

		const saved = (await this.loadData()) as Partial<EnhancedSettings> | null;
		this.settings = {
			folders: { ...DEFAULT_FOLDER_SETTINGS, ...(saved?.folders ?? {}) },
			deletion: { ...DEFAULT_DELETE_SETTINGS, ...(saved?.deletion ?? {}) },
			detailsToolbar: saved?.detailsToolbar ?? DEFAULT_SETTINGS.detailsToolbar,
			statusDoneShortcut: saved?.statusDoneShortcut ?? DEFAULT_SETTINGS.statusDoneShortcut,
		};
		this.register(installDetailsToolbar(this.app, () => this.settings.detailsToolbar));
		this.register(installStatusShortcut(this.app, () => this.settings.statusDoneShortcut));
		this.addSettingTab(new EnhancedSettingTab(this.app, this));
		this.addCommand({
			id: "organize-task-folders",
			name: "Organize task folders…",
			callback: () => void this.previewOrganize(),
		});
		this.addCommand({
			id: "undo-organize-task-folders",
			name: "Undo last task-folder organize",
			callback: () => void this.undoOrganize(),
		});
		this.addCommand({
			id: "preview-archived-task-deletion",
			name: "Preview archived-task deletion…",
			callback: () => this.previewCleanup(),
		});
		// Keeping a task out of the deletion rules: a command for the open note,
		// and an item on any note's right-click menu (file explorer, tab, links).
		this.addCommand({
			id: "toggle-keep-from-deletion",
			name: "Keep this task from automatic deletion (toggle)",
			checkCallback: (checking) => {
				const file = this.app.workspace.getActiveFile();
				if (!file || file.extension !== "md" || !taskState(this.app, file)) return false;
				if (!checking) void this.toggleKeep(file);
				return true;
			},
		});
		this.registerEvent(
			this.app.workspace.on("file-menu", (menu, file) => {
				if (!(file instanceof TFile) || file.extension !== "md" || !taskState(this.app, file)) return;
				menu.addItem((item) =>
					item
						.setTitle(isRetained(this.app, file) ? "Allow automatic deletion" : "Keep from automatic deletion")
						.setIcon("shield")
						.onClick(() => void this.toggleKeep(file))
				);
			})
		);
		// A device with deletion on checks now and then; on others this does nothing.
		this.registerInterval(window.setInterval(() => void this.autoCleanup(), CLEANUP_INTERVAL_MS));

		this.app.workspace.onLayoutReady(() => {
			this.registerPivotView();
			this.rebuildUnknownPivotLeaves();
			// Once at startup too, after the metadata index has settled.
			this.registerInterval(window.setTimeout(() => void this.autoCleanup(), 30_000));
			// After layout-ready, so the metadata index startup fires isn't
			// mistaken for every note changing at once.
			this.registerEvent(this.app.metadataCache.on("changed", (file) => this.scheduleAutoOrganize(file)));
			// TaskNotes moves a task to its archive folder on archiving and back
			// on unarchiving, sometimes after the property change above fired:
			// file it from wherever it landed, and clear the archive folders it
			// left empty.
			this.registerEvent(
				this.app.vault.on("rename", (file, oldPath) => {
					if (!(file instanceof TFile)) return;
					this.scheduleAutoOrganize(file);
					void this.pruneVacatedArchiveFolder(oldPath);
				})
			);
		});
	}

	async saveSettings(): Promise<void> {
		await this.saveData(this.settings);
	}

	get autoOrganize(): boolean {
		return this.app.loadLocalStorage(AUTO_ORGANIZE_KEY) === true;
	}

	set autoOrganize(on: boolean) {
		this.app.saveLocalStorage(AUTO_ORGANIZE_KEY, on ? true : null);
	}

	get autoDelete(): boolean {
		return this.app.loadLocalStorage(AUTO_DELETE_KEY) === true;
	}

	set autoDelete(on: boolean) {
		this.app.saveLocalStorage(AUTO_DELETE_KEY, on ? true : null);
	}

	private async toggleKeep(file: TFile): Promise<void> {
		// A #keep tag keeps a note too, and isn't something to flip from here.
		const tagged = isRetained(this.app, file) && this.app.metadataCache.getFileCache(file)?.frontmatter?.retain === undefined;
		if (tagged) {
			new Notice(`“${file.basename}” is kept by its #keep tag; remove the tag to allow deletion.`);
			return;
		}
		const kept = await toggleRetain(this.app, file);
		new Notice(kept ? `“${file.basename}” will not be deleted automatically.` : `“${file.basename}” can be deleted automatically again.`);
	}

	/** One deletion pass, on a device where it's switched on. */
	private async autoCleanup(): Promise<void> {
		if (!this.autoDelete) return;
		await runCleanup(this.app, this.settings.deletion);
	}

	/** What's ready to delete, waiting and not yet timed; deletes what's ready only on confirmation. Changes nothing otherwise. */
	previewCleanup(): void {
		const plan = planCleanup(this.app, this.settings.deletion);
		new CleanupPreviewModal(this.app, plan, this.settings.deletion, () => {
			void (async () => {
				// Starting the clock on the unstamped ones is part of a confirmed run, not of looking.
				await stampArchived(this.app, plan);
				const deleted = await deleteReady(this.app, this.settings.deletion, plan);
				new Notice(`Deleted ${deleted} archived task${deleted === 1 ? "" : "s"} (moved to the trash).`);
			})();
		}).open();
	}

	/** The dry run: works out every folder and move, shows them, and changes nothing until confirmed. */
	async previewOrganize(): Promise<void> {
		const rules = await loadFolderRules(this.app, this.settings.folders);
		if (!rules) return;
		const plan = planMoves(this.app, rules);
		new FolderPreviewModal(this.app, plan, () => {
			void (async () => {
				const done = await applyPlan(this.app, plan);
				this.lastMoves = { moves: done, root: plan.root, keepEmpty: plan.keepEmpty };
				const created = plan.createFolders.length > 0 ? `Created ${plan.createFolders.length} folders. ` : "";
				new Notice(
					`${created}Moved ${done.length} of ${plan.moves.length} task notes. ` +
						`"Undo last task-folder organize" moves them back.`
				);
			})();
		}).open();
	}

	async undoOrganize(): Promise<void> {
		if (!this.lastMoves || this.lastMoves.moves.length === 0) {
			new Notice("Nothing to undo: no task notes have been organized this session.");
			return;
		}
		const { moves, root, keepEmpty } = this.lastMoves;
		this.lastMoves = null;
		const count = await undoMoves(this.app, moves, root, keepEmpty);
		new Notice(`Moved ${count} task note${count === 1 ? "" : "s"} back.`);
	}

	/**
	 * Automatic filing, when switched on for this device: a task note whose
	 * properties changed is filed a moment later, once TaskNotes' own writes
	 * to it have settled. One note at a time, so it never sweeps the vault.
	 */
	private scheduleAutoOrganize(file: TFile): void {
		if (!this.autoOrganize || file.extension !== "md") return;
		// Keyed by the note, not its path, so a move in between (TaskNotes
		// archiving it) doesn't leave a second timer behind.
		const pending = this.pendingAutoMoves.get(file);
		if (pending !== undefined) window.clearTimeout(pending);
		const timer = window.setTimeout(() => {
			this.pendingAutoMoves.delete(file);
			void (async () => {
				// Planned from wherever the note is now, not where it was when
				// this was scheduled.
				const rules = await loadFolderRules(this.app, this.settings.folders, true);
				if (!rules || !this.app.vault.getAbstractFileByPath(file.path)) return;
				const plan = planMoves(this.app, rules, file);
				if (plan.moves.length === 0) return;
				const done = await applyPlan(this.app, plan);
				for (const move of done) {
					new Notice(`Filed “${move.file.basename}” in ${move.to.slice(0, move.to.lastIndexOf("/"))}`);
				}
			})();
		}, AUTO_ORGANIZE_DELAY_MS);
		this.pendingAutoMoves.set(file, timer);
	}

	/** After a note leaves a folder in the archive tree, removes the folders that left empty (up to the archive folder). */
	private async pruneVacatedArchiveFolder(oldPath: string): Promise<void> {
		if (!this.autoOrganize) return;
		const settings = taskNotesSettings(this.app);
		const archive = settings.moveArchivedTasks === true ? settings.archiveFolder?.trim() : undefined;
		if (!archive || archive.includes("{{")) return;
		const root = normalizePath(archive);
		const folder = parentOf(oldPath);
		if (folder !== root && isUnder(folder, root)) await pruneEmpty(this.app, folder, root);
	}

	/**
	 * Looks up TaskNotes' *own* registered "tasknotesKanban" Bases view
	 * registration via the same internal Bases registrations map TaskNotes'
	 * own bases/api.ts already reads from (getBasesAPI). We use this only to
	 * borrow its `factory` — the real, live KanbanView constructor — never to
	 * modify TaskNotes' registration itself.
	 */
	private getStockKanbanFactory(): BasesViewFactory | null {
		const internalPlugins = (this.app as unknown as AppWithInternalPlugins).internalPlugins;
		const basesPlugin = internalPlugins?.getEnabledPluginById?.("bases");
		const registration = basesPlugin?.registrations?.[STOCK_KANBAN_VIEW_ID];
		if (!registration?.factory) {
			console.warn(
				"[tasknotes-enhanced] TaskNotes' Kanban view isn't registered — is TaskNotes enabled?"
			);
			return null;
		}
		return registration.factory;
	}

	private buildPivotViewFactory(): BasesViewFactory {
		return (controller: unknown, containerEl: HTMLElement): BasesView => {
			const stockFactory = this.getStockKanbanFactory();
			if (!stockFactory) {
				throw new Error("[tasknotes-enhanced] TaskNotes Kanban view factory unavailable.");
			}

			// Create a genuine TaskNotes KanbanView instance — same class,
			// same card rendering, same context menus as the stock board. We
			// only patch `render` on *this one instance* (not the shared
			// prototype), so the stock Kanban view stays completely
			// unaffected even if this patch misbehaves.
			// eslint-disable-next-line @typescript-eslint/no-explicit-any
			const instance = stockFactory(controller as any, containerEl);
			// eslint-disable-next-line @typescript-eslint/no-explicit-any
			patchKanbanInstanceForPivot(instance as any);
			return instance;
		};
	}

	/**
	 * A base restored at startup can render before the pivot view type is
	 * registered (that waits for layout-ready, after TaskNotes), and then shows
	 * "Unknown view type: tasknotesPivot" until reopened. Rebuild those leaves
	 * once the type exists.
	 */
	private rebuildUnknownPivotLeaves(): void {
		this.app.workspace.iterateAllLeaves((leaf) => {
			const view = leaf.view;
			if (view?.getViewType?.() !== "bases") return;
			if (!(view.containerEl?.textContent ?? "").includes(`Unknown view type: ${PIVOT_VIEW_TYPE}`)) return;
			const rebuild = (leaf as unknown as { rebuildView?: () => unknown }).rebuildView;
			if (typeof rebuild === "function") void rebuild.call(leaf);
		});
	}

	private registerPivotView(): void {
		try {
			const success = this.registerBasesView(PIVOT_VIEW_TYPE, {
				name: "TaskNotes Pivot",
				icon: "layout-grid",
				factory: this.buildPivotViewFactory(),
				options: () => [
					{
						type: "multitext",
						key: "rows",
						displayName: "Rows (hierarchy, outermost first)",
						default: [],
					},
					{
						type: "multitext",
						key: "columns",
						displayName: "Columns (hierarchy, outermost first)",
						default: [],
					},
					{
						// The Properties toolbar (config.getOrder()) works and
						// reflects live toggles — we read it directly and convert
						// it ourselves, since TaskNotes' own conversion is lossy
						// for a Bases context (see patchKanbanPivot.ts). This
						// stays empty by default so the toolbar is the one
						// source of truth; only set it to force a specific list
						// regardless of what's toggled.
						type: "multitext",
						key: "visibleProperties",
						displayName: "Visible card properties (blank = use the Properties toolbar)",
						default: [],
					},
					{
						type: "slider",
						key: "columnWidth",
						displayName: "Column Width",
						default: 280,
						min: 200,
						max: 500,
						step: 20,
					},
					{
						// Backs the A− / A+ buttons in the board's banner. Scales
						// the text on cards and headers; with Fit columns, smaller
						// text means each column shows more before reaching the
						// Column Width ceiling.
						type: "slider",
						key: "textScale",
						displayName: "Text size (%)",
						default: 100,
						min: 60,
						max: 160,
						step: 10,
					},
					{
						type: "toggle",
						key: "ultraCompact",
						displayName: "Ultra compact cards (title only)",
						default: false,
					},
					{
						type: "toggle",
						key: "stackColumns",
						displayName: "Stack outer columns as separate tables, top to bottom",
						default: false,
					},
					{
						// The row hierarchy's counterpart of the one above:
						// one table per outer row value, side by side.
						type: "toggle",
						key: "stackRows",
						displayName: "Stack outer rows as separate tables, side by side",
						default: false,
					},
					{
						// Nested sections instead of a grid — nothing side by
						// side, so a phone never scrolls sideways.
						type: "toggle",
						key: "listLayout",
						displayName: "List layout (nested sections instead of a grid)",
						default: false,
					},
					{
						// Per-column sizing instead of one fixed width; Column
						// Width above becomes the upper bound rather than the
						// exact width.
						type: "toggle",
						key: "fitColumnWidth",
						displayName: "Fit columns to content (up to Column Width)",
						default: false,
					},
					{
						type: "slider",
						key: "maxSwimlaneHeight",
						displayName: "Max Row Height (3× for lists in Compact cols)",
						default: 600,
						min: 300,
						max: 1200,
						step: 50,
					},
					{
						type: "toggle",
						key: "hideEmptyColumns",
						displayName: "Hide Empty Columns",
						default: false,
					},
					{
						type: "toggle",
						key: "hideEmptySwimLanes",
						displayName: "Hide Empty Rows",
						default: false,
					},
					{
						// Packs each row's cells leftward, dropping empty
						// column-cells entirely, at the cost of no longer lining
						// up with the shared column headers above.
						type: "toggle",
						key: "compactEmptyRowCells",
						displayName: "Compact Rows (hide empty cells, breaks column alignment)",
						default: false,
					},
					{
						// Packs each column's cells upward, dropping empty
						// row-cells entirely, at the cost of no longer lining up
						// with the shared row sidebar on the left.
						type: "toggle",
						key: "compactEmptyColumnCells",
						displayName: "Compact Columns (hide empty cells, breaks row alignment)",
						default: false,
					},
					{
						// Compact Columns hides the button regardless, until the
						// board's Hide [+] chip is clicked while it's on.
						type: "toggle",
						key: "hideAddButton",
						displayName: "Hide the + add-task button (Compact Columns hides it too)",
						default: false,
					},
					{
						type: "text",
						key: "hideAddButtonCompact",
						displayName: "Hide + Set Under Compact Columns (Advanced)",
						placeholder: "Auto-managed by the Hide [+] chip",
						default: "",
					},
					{
						// Either the JSON itself, or a vault path to a .json
						// file — anything beyond a couple of levels is far
						// easier to maintain as a real file.
						type: "text",
						key: "enumerations",
						displayName: "Enumerations (JSON, or path to a .json file)",
						placeholder: 'TaskNotes/enumerations.json  —  or  {"focus": {"Self": ["Medical"]}}',
						default: "",
					},
					{
						type: "text",
						key: "pinnedColumns",
						displayName: "Pinned Columns",
						placeholder: "Comma-separated column values to keep visible",
						default: "",
					},
					{
						type: "text",
						key: "columnOrder",
						displayName: "Column Order (Advanced)",
						placeholder: "Auto-managed when dragging column headers",
						default: "{}",
					},
					{
						type: "text",
						key: "rowOrder",
						displayName: "Row Order (Advanced)",
						placeholder: "Auto-managed when dragging row headers",
						default: "{}",
					},
					{
						// A toggleable quick-filter bar, independent of Bases' own
						// filters: YAML (which is applied by Bases' query engine
						// before any view sees the data — we can't dynamically
						// rewrite that at runtime). Each line defines one filter:
						// "Label | property | operator | value" where operator is
						// one of = != isEmpty isNotEmpty contains (value omitted
						// for the isEmpty/isNotEmpty operators). Active toggles
						// are ANDed together.
						type: "multitext",
						key: "quickFilters",
						displayName: "Quick filters (Label | property | operator | value)",
						default: [],
					},
					{
						type: "text",
						key: "quickFilterActive",
						displayName: "Active Quick Filters (Advanced)",
						placeholder: "Auto-managed when toggling quick filters",
						default: "[]",
					},
					{
						// Backs the "Mask None" chip in the board's OPTIONS group.
						type: "toggle",
						key: "hideNoneCoordinates",
						displayName: 'Mask "None" rows/columns',
						default: false,
					},
					{
						// Backs "Mask None (L1)": the same mask, applied to the
						// outermost row/column level only.
						type: "toggle",
						key: "hideNoneOuterCoordinates",
						displayName: 'Mask "None" on the outermost row/column level only',
						default: false,
					},
					{
						type: "text",
						key: "hiddenCoordinates",
						displayName: "Hidden Values (Advanced)",
						placeholder: "Auto-managed when double-clicking a row/column card",
						default: "[]",
					},
					{
						type: "text",
						key: "hiddenPaths",
						displayName: "Hidden Coordinates (Advanced)",
						placeholder: "Auto-managed when clicking a nested row/column card",
						default: "[]",
					},
					{
						type: "text",
						key: "disabledRowLevels",
						displayName: "Disabled Row Levels (Advanced)",
						placeholder: "Auto-managed when toggling row level buttons",
						default: "[]",
					},
					{
						type: "text",
						key: "disabledColumnLevels",
						displayName: "Disabled Column Levels (Advanced)",
						placeholder: "Auto-managed when toggling column level buttons",
						default: "[]",
					},
					{
						type: "text",
						key: "foldColumnsBefore",
						displayName: "Fold Columns Before (Advanced)",
						placeholder: "Auto-managed by the < on column headers",
						default: "",
					},
					{
						type: "text",
						key: "foldRowsBefore",
						displayName: "Fold Rows Above (Advanced)",
						placeholder: "Auto-managed by the ^ on row headers",
						default: "",
					},
					{
						// Whether rows/columns are currently swapped, so Reset
						// knows to swap them back.
						type: "text",
						key: "transposed",
						displayName: "Transposed (Advanced)",
						placeholder: "Auto-managed by the Transpose button",
						default: "",
					},
					{
						type: "toggle",
						key: "enableSearch",
						displayName: "Enable search box",
						default: false,
					},
					{
						// Off by default, like every other toggle: a task whose
						// property holds a list shows under each of its values.
						// Replaces TaskNotes' own explodeListColumns (default on),
						// which readViewOptions now derives from this.
						type: "toggle",
						key: "joinLists",
						displayName: "Join lists (one row/column per whole list, not per item)",
						default: false,
					},
					{
						type: "dropdown",
						key: "cardLayout",
						displayName: "Card layout",
						default: "default",
						options: KANBAN_CARD_LAYOUT_OPTIONS,
					},
					{
						type: "dropdown",
						key: "expandedRelationshipFilterMode",
						displayName: "Expanded relationships",
						default: "inherit",
						options: EXPANDED_RELATIONSHIP_FILTER_MODE_OPTIONS,
					},
					{
						type: "toggle",
						key: "showProjects",
						displayName: "Show projects (initiatives, components, and cards with subtasks)",
						default: false,
					},
					{
						type: "dropdown",
						key: "showProjectsLevel",
						displayName: "Show projects: which projects",
						default: "all",
						options: {
							all: "All projects",
							top: "Top-level (initiative/component, or a project directly below one or with no parent)",
							intermediate: "Intermediate (under another project)",
						},
					},
					{
						type: "toggle",
						key: "showTasks",
						displayName: "Show tasks (everything that isn't a project)",
						default: false,
					},
					{
						type: "dropdown",
						key: "showTasksLink",
						displayName: "Show tasks: which tasks",
						default: "all",
						options: { all: "All tasks", linked: "Sub-tasks (linked to a project)", unlinked: "Pure tasks (not linked to a project)" },
					},
					{
						type: "toggle",
						key: "hideTopLevelSubtasks",
						displayName: "Hide top-level subtasks",
						default: false,
					},
					{
						type: "toggle",
						key: "hideProjects",
						displayName: "Hide projects (tasks that have subtasks)",
						default: false,
					},
					{
						type: "toggle",
						key: "showOnlyProjects",
						displayName: "Show only projects (with subtasks; top-level or under an initiative)",
						default: false,
					},
					{
						// Off by default: archived tasks stay out of the board
						// unless this is on.
						type: "toggle",
						key: "showArchived",
						displayName: "Show archived tasks",
						default: false,
					},
					{
						// Off by default: done tasks stay out of the board
						// unless this is on.
						type: "toggle",
						key: "showDone",
						displayName: "Show done tasks",
						default: false,
					},
					{
						type: "toggle",
						key: "hideFuture",
						displayName: "Hide future cards (priority: future)",
						default: false,
					},
				],
			});

			if (!success) {
				console.warn(
					"[tasknotes-enhanced] Bases plugin not available; Pivot view not registered."
				);
			}
		} catch (error) {
			console.error("[tasknotes-enhanced] Failed to register Pivot view", error);
		}
	}

	onunload(): void {
		// Public Bases API has no unregister method; stale registration is
		// harmless until Obsidian reloads (same approach TaskNotes itself uses).
		for (const timer of this.pendingAutoMoves.values()) window.clearTimeout(timer);
	}
}

class EnhancedSettingTab extends PluginSettingTab {
	// Named apart from the base class's own (public) `plugin`.
	private enhanced: TaskNotesEnhancedPlugin;

	constructor(app: App, plugin: TaskNotesEnhancedPlugin) {
		super(app, plugin);
		this.enhanced = plugin;
	}

	display(): void {
		const { containerEl } = this;
		containerEl.empty();
		new Setting(containerEl).setName("Task and archive folders").setHeading();
		const folders = this.enhanced.settings.folders;
		const save = () => void this.enhanced.saveSettings();

		// The archive half depends on TaskNotes' own settings, so say which way it is now.
		const tn = taskNotesSettings(this.app);
		const archiveFolder = tn.archiveFolder?.trim();
		const archiveNote = containerEl.createEl("p", { cls: "setting-item-description" });
		archiveNote.setText(
			tn.moveArchivedTasks === true && archiveFolder && !archiveFolder.includes("{{")
				? `Applies to archived tasks too: TaskNotes' "Move archived tasks" is on, so archived tasks are filed under its archive folder (${archiveFolder}) by the same levels and exceptions below, and filed back under the root folder when unarchived.`
				: archiveFolder?.includes("{{")
					? `Archived tasks: TaskNotes' archive folder (${archiveFolder}) is a template, so TaskNotes' own routing decides where they go; these settings file active tasks only.`
					: `Archived tasks: TaskNotes' "Move archived tasks" is off, so archived tasks stay where they are. Turn it on in TaskNotes' settings and archived tasks are filed under its archive folder${archiveFolder ? ` (${archiveFolder})` : ""} by the same levels and exceptions below.`
		);

		new Setting(containerEl)
			.setName("Root folder")
			.setDesc(
				"Active task notes under this folder are filed into subfolders of it; archived ones into the same subfolders under the archive folder (see above). Notes anywhere else are left alone."
			)
			.addText((text) =>
				text
					.setPlaceholder("TaskNotes/Tasks")
					.setValue(folders.root)
					.onChange((value) => {
						folders.root = value.trim();
						save();
					})
			);

		new Setting(containerEl)
			.setName("Folder levels")
			.setDesc(
				"Properties, outermost first, comma-separated: each is a folder level named by the note's value, in both the task and the archive folder. A note missing a value stops at the level above."
			)
			.addText((text) =>
				text
					.setPlaceholder("domain, focus")
					.setValue(folders.levels.join(", "))
					.onChange((value) => {
						folders.levels = value
							.split(",")
							.map((part) => part.trim())
							.filter((part) => part.length > 0);
						save();
					})
			);

		const exceptionsSetting = new Setting(containerEl)
			.setName("Exceptions")
			.setDesc(
				'One per line: other levels for notes with given values, e.g. "focus=People: domain, focus, person". Join conditions with "&", give alternative values with "|". The first line that matches wins.'
			);
		const exceptionStatus = exceptionsSetting.descEl.createDiv({ cls: "pivot-settings__status" });
		const showExceptionStatus = () => {
			const problems = folders.exceptions
				.filter((line) => line.trim())
				.map((line) => ({ line, parsed: parseException(line) }))
				.filter(({ parsed }) => typeof parsed === "string")
				.map(({ line, parsed }) => `“${line}”: ${parsed as string}`);
			exceptionStatus.setText(problems.join("\n"));
		};
		exceptionsSetting.addTextArea((area) => {
			area
				.setPlaceholder("focus=People: domain, focus, person")
				.setValue(folders.exceptions.join("\n"))
				.onChange((value) => {
					folders.exceptions = value.split("\n").map((line) => line.trim()).filter((line) => line.length > 0);
					showExceptionStatus();
					save();
				});
			area.inputEl.rows = 3;
			area.inputEl.addClass("pivot-settings__textarea");
		});
		showExceptionStatus();

		new Setting(containerEl)
			.setName("Card layout")
			.setDesc(
				"Below the levels, file each task by its kind and what it belongs to: system cards in the focus folder; components in components/<name>; periodic, event, scheduled and reference cards in their component's folder (or the focus folder); initiatives in tasks/<name>; other tasks in tasks/<initiative they belong to> (or tasks/); capture and future cards in _inbox. Folders named data and reference are never touched. Exceptions (People) stay flat. Same rules as TaskNotes/Views/refile.py."
			)
			.addToggle((toggle) =>
				toggle.setValue(folders.cardLayout).onChange((value) => {
					folders.cardLayout = value;
					save();
				})
			);

		new Setting(containerEl)
			.setName("Create folders from enumerations")
			.setDesc(
				"Organizing also creates a folder for every declared combination of values (in the file below), so the whole tree exists before tasks need it, and keeps folders that empty out."
			)
			.addToggle((toggle) =>
				toggle.setValue(folders.createFromEnumerations).onChange((value) => {
					folders.createFromEnumerations = value;
					save();
				})
			);

		new Setting(containerEl)
			.setName("Enumerations file")
			.setDesc("The same JSON file the pivot view's Enumerations option takes.")
			.addText((text) =>
				text
					.setPlaceholder("TaskNotes/Views/enumerations.json")
					.setValue(folders.enumerationsPath)
					.onChange((value) => {
						folders.enumerationsPath = value.trim();
						save();
					})
			);

		new Setting(containerEl)
			.setName("Organize now")
			.setDesc(
				"Shows every folder to create and note to move first — active and archived tasks alike; nothing changes until you confirm."
			)
			.addButton((button) => button.setButtonText("Preview…").onClick(() => void this.enhanced.previewOrganize()));

		new Setting(containerEl)
			.setName("File task notes automatically on this device")
			.setDesc(
				"Moves a task note into place whenever its properties change, and whenever TaskNotes archives or unarchives it (when its \"Move archived tasks\" is on). Set per device and not synced: switch it on for one device only, so two devices never move the same notes at once."
			)
			.addToggle((toggle) =>
				toggle.setValue(this.enhanced.autoOrganize).onChange((value) => {
					this.enhanced.autoOrganize = value;
				})
			);

		this.displayDeletion(containerEl);

		new Setting(containerEl).setName("Task cards").setHeading();
		new Setting(containerEl)
			.setName("Ctrl+click status to mark done")
			.setDesc(
				"Ctrl+click (Cmd+click on a Mac) on a task card's status dot sets it straight to your completed status, skipping the ones in between — on any TaskNotes card. A recurring task completes today's occurrence instead. A plain click still moves to the next status, Shift+click to the previous."
			)
			.addToggle((toggle) =>
				toggle.setValue(this.enhanced.settings.statusDoneShortcut).onChange((value) => {
					this.enhanced.settings.statusDoneShortcut = value;
					void this.enhanced.saveSettings();
				})
			);

		new Setting(containerEl).setName("Task details").setHeading();
		new Setting(containerEl)
			.setName("Formatting toolbar")
			.setDesc(
				"Bold, italic, headings, lists, checklists, links and more above the details editor in TaskNotes' task window — Obsidian's own formatting commands, as one row of buttons. Applies from the next task window opened."
			)
			.addToggle((toggle) =>
				toggle.setValue(this.enhanced.settings.detailsToolbar).onChange((value) => {
					this.enhanced.settings.detailsToolbar = value;
					void this.enhanced.saveSettings();
				})
			);
	}

	private displayDeletion(containerEl: HTMLElement): void {
		new Setting(containerEl).setName("Archived-task deletion").setHeading();
		const deletion = this.enhanced.settings.deletion;
		const save = () => void this.enhanced.saveSettings();

		new Setting(containerEl)
			.setName("Rule properties")
			.setDesc("The properties each rule's values refer to, in order, comma-separated.")
			.addText((text) =>
				text
					.setPlaceholder("priority, action, item")
					.setValue(deletion.levels.join(", "))
					.onChange((value) => {
						deletion.levels = value
							.split(",")
							.map((part) => part.trim())
							.filter((part) => part.length > 0);
						save();
					})
			);

		new Setting(containerEl)
			.setName("Rules")
			.setDesc(
				'One per line: values for those properties, comma-separated, "*" for any. "Administration, Errands, *" matches every archived task whose priority is Administration and action is Errands. Archived tasks matching none are kept.'
			)
			.addTextArea((area) => {
				area
					.setPlaceholder("Administration, Errands, *")
					.setValue(deletion.rules.join("\n"))
					.onChange((value) => {
						deletion.rules = value.split("\n").map((line) => line.trim()).filter((line) => line.length > 0);
						save();
					});
				area.inputEl.rows = 3;
				area.inputEl.addClass("pivot-settings__textarea");
			});

		new Setting(containerEl)
			.setName("Delete after (days)")
			.setDesc(
				'How long a matching task stays archived before it\'s deleted, counted from its "dateArchived" property — which this plugin adds when it first sees the task archived.'
			)
			.addText((text) => {
				text.inputEl.type = "number";
				text.inputEl.min = "0";
				text
					.setValue(String(deletion.afterDays))
					.onChange((value) => {
						const days = Number(value);
						if (Number.isFinite(days) && days >= 0) {
							deletion.afterDays = days;
							save();
						}
					});
			});

		new Setting(containerEl)
			.setName("Preview")
			.setDesc(
				"Which archived tasks are ready to delete now and which are still within the waiting period (and until when). Deletes only what's ready, and only if you confirm."
			)
			.addButton((button) => button.setButtonText("Preview…").onClick(() => this.enhanced.previewCleanup()));

		new Setting(containerEl)
			.setName("Delete archived tasks automatically on this device")
			.setDesc(
				"Checks every 30 minutes (and at startup): starts the waiting period for newly archived matches and deletes the ones whose waiting period is over, the way TaskNotes' own Delete does — to the trash. Per device, not synced: switch it on for one device only."
			)
			.addToggle((toggle) =>
				toggle.setValue(this.enhanced.autoDelete).onChange((value) => {
					this.enhanced.autoDelete = value;
				})
			);
	}
}
