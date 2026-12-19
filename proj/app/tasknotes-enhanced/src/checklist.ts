import { App, Component, EventRef, Keymap, MarkdownRenderer, Modal, TFile } from "obsidian";
import type { TaskInfo } from "./types";

/**
 * A checklist note — a task whose body is mostly "- [ ]" lines — opened from
 * its card's progress bar in a popup of its own: just the body, rendered, with
 * every checkbox writing straight back to its line. TaskNotes' detail view
 * puts the body in one small box among a page of other fields, which is no
 * way to work down a long list.
 */

// "- [ ] x", "* [x] x", "1. [/] x", and the same inside a quote or callout.
// Group 1 runs up to and including the "[", group 2 is the mark inside it.
const TASK_LINE = /^((?:[ \t]*>)*[ \t]*(?:[-*+]|\d+[.)])[ \t]+\[)(.)\](?=\s|$)/;
const FENCE = /^(?:[ \t]*>)*[ \t]*(`{3,}|~{3,})/;

// A double-click on the progress bar opens the popup on its first click; the
// second then lands on the backdrop, which would close it again.
const DOUBLE_CLICK_GRACE_MS = 500;

export type TaskLine = { line: number; mark: string; topLevel: boolean };

/** The line the body starts on: the one after the frontmatter, if there is any. */
export function bodyStartLine(lines: string[]): number {
	if (lines[0]?.trim() !== "---") return 0;
	for (let i = 1; i < lines.length; i++) if (lines[i].trim() === "---") return i + 1;
	return 0;
}

/**
 * Every checkbox line from `from` on, in order. Lines inside code fences and
 * %% comments are skipped: they render no checkbox.
 */
export function findTaskLines(lines: string[], from = 0): TaskLine[] {
	const out: TaskLine[] = [];
	let fence: string | null = null;
	let inComment = false;
	for (let i = from; i < lines.length; i++) {
		const line = lines[i];
		const fenceMatch = FENCE.exec(line);
		if (fence) {
			if (fenceMatch && fenceMatch[1][0] === fence[0] && fenceMatch[1].length >= fence.length) fence = null;
			continue;
		}
		if (fenceMatch) {
			fence = fenceMatch[1];
			continue;
		}
		const commentMarks = line.split("%%").length - 1;
		if (inComment) {
			if (commentMarks % 2 === 1) inComment = false;
			continue;
		}
		const match = TASK_LINE.exec(line);
		if (match) {
			// Indentation inside a quote starts after its "> ".
			const indent = /^[ \t]*/.exec(match[1].replace(/^(?:[ \t]*> ?)*/, ""))?.[0] ?? "";
			out.push({ line: i, mark: match[2], topLevel: indent.length === 0 });
		}
		if (commentMarks % 2 === 1) inComment = true;
	}
	return out;
}

/**
 * `text` with the checkbox on line `line` set to `mark`, or null when that
 * line no longer holds a checkbox marked `expected` — the note changed
 * underneath the popup.
 */
export function setTaskMark(text: string, line: number, expected: string, mark: string): string | null {
	const lines = text.split("\n");
	return markLine(lines, line, expected, mark) ? lines.join("\n") : null;
}

/** Sets the mark on `lines[line]` in place, if it's a checkbox still marked `expected`. */
function markLine(lines: string[], line: number, expected: string, mark: string): boolean {
	const match = TASK_LINE.exec(lines[line] ?? "");
	if (!match || match[2] !== expected) return false;
	const at = match[1].length;
	lines[line] = lines[line].slice(0, at) + mark + lines[line].slice(at + 1);
	return true;
}

export type MarkChange = { line: number; from: string; to: string };

const isCancelled = (mark: string) => mark === "-";
const isDone = (mark: string) => mark.toLowerCase() === "x";

/**
 * Every checkbox in the body checked ("x") or unchecked (" "), nested ones
 * included. A cancelled ("-") one stays cancelled either way: checking it
 * would claim it was done, unchecking it would bring it back.
 */
export function setAllTaskMarks(text: string, done: boolean): { text: string; changes: MarkChange[] } {
	const lines = text.split("\n");
	const changes: MarkChange[] = [];
	for (const task of findTaskLines(lines, bodyStartLine(lines))) {
		if (isCancelled(task.mark)) continue;
		const to = done ? "x" : " ";
		if (done ? isDone(task.mark) : task.mark === " ") continue;
		markLine(lines, task.line, task.mark, to);
		changes.push({ line: task.line, from: task.mark, to });
	}
	return { text: lines.join("\n"), changes };
}

/** `changes` put back, skipping any line that's been changed again since. */
export function revertMarks(text: string, changes: MarkChange[]): string {
	const lines = text.split("\n");
	for (const change of changes) markLine(lines, change.line, change.to, change.from);
	return lines.join("\n");
}

/** Done/total as the card's progress bar counts them: top-level items only, cancelled ("-") ones left out. */
export function checklistProgress(tasks: TaskLine[]): { done: number; total: number } {
	const counted = tasks.filter((task) => task.topLevel && !isCancelled(task.mark));
	return { done: counted.filter((task) => isDone(task.mark)).length, total: counted.length };
}

/** Letters and digits only, for checking a rendered item against its source line. */
function normalize(text: string): string {
	return text.toLowerCase().replace(/[^a-z0-9]+/g, "");
}

/** A list item's own text, without the items nested under it. */
function ownText(item: Element): string {
	let text = "";
	item.childNodes.forEach((node) => {
		const tag = (node as Element).tagName;
		if (tag === "UL" || tag === "OL") return;
		text += node.textContent ?? "";
	});
	return text;
}

export class ChecklistModal extends Modal {
	private component = new Component();
	private text = "";
	private openedAt = 0;
	private writes: Promise<unknown> = Promise.resolve();
	private modifyRef: EventRef | null = null;
	private countEl!: HTMLElement;
	private fillEl!: HTMLElement;
	private noticeEl!: HTMLElement;
	private statusEl!: HTMLElement;
	private bodyEl!: HTMLElement;

	constructor(
		app: App,
		private readonly file: TFile,
		private readonly heading: string
	) {
		super(app);
	}

	onOpen(): void {
		this.openedAt = Date.now();
		this.modalEl.addClass("pivot-checklist-modal");
		this.titleEl.setText(this.heading);
		this.containerEl.addEventListener(
			"click",
			(event) => {
				const target = event.target as HTMLElement | null;
				if (target?.hasClass?.("modal-bg") && Date.now() - this.openedAt < DOUBLE_CLICK_GRACE_MS) event.stopPropagation();
			},
			true
		);

		const bar = this.contentEl.createDiv({ cls: "pivot-checklist__bar" });
		const progress = bar.createDiv({ cls: "pivot-checklist__progress" });
		this.fillEl = progress.createDiv({ cls: "pivot-checklist__progress-track" }).createDiv({ cls: "pivot-checklist__progress-fill" });
		this.countEl = progress.createSpan({ cls: "pivot-checklist__count" });
		const actions = bar.createDiv({ cls: "pivot-checklist__actions" });
		actions.createEl("button", { text: "Check all" }).addEventListener("click", () => this.setAll(true));
		actions.createEl("button", { text: "Uncheck all" }).addEventListener("click", () => this.setAll(false));
		const open = actions.createEl("button", { cls: "pivot-checklist__open", text: "Open note" });
		open.addEventListener("click", () => {
			void this.app.workspace.getLeaf("tab").openFile(this.file);
			this.close();
		});
		this.statusEl = this.contentEl.createDiv({ cls: "pivot-checklist__status" });
		this.noticeEl = this.contentEl.createDiv({ cls: "pivot-checklist__notice" });
		this.bodyEl = this.contentEl.createDiv({ cls: "pivot-checklist__body markdown-rendered" });

		// Links go where they would from the note itself.
		this.bodyEl.addEventListener("click", (event) => {
			const link = (event.target as HTMLElement | null)?.closest?.("a.internal-link");
			if (!link) return;
			event.preventDefault();
			const href = link.getAttribute("data-href") ?? link.getAttribute("href");
			if (!href) return;
			void this.app.workspace.openLinkText(href, this.file.path, Keymap.isModEvent(event as MouseEvent));
			this.close();
		});

		// Edited elsewhere while open (its editor, another device syncing in):
		// show the note as it is now. The popup's own writes are waited out
		// first, so they don't count as someone else's.
		this.modifyRef = this.app.vault.on("modify", (changed) => {
			if (changed.path !== this.file.path) return;
			this.writes = this.writes.then(async () => {
				const text = await this.app.vault.cachedRead(this.file);
				if (text !== this.text) await this.render(true);
			});
		});

		void this.render(false);
	}

	onClose(): void {
		if (this.modifyRef) this.app.vault.offref(this.modifyRef);
		this.modifyRef = null;
		this.component.unload();
		this.contentEl.empty();
	}

	private async render(keepScroll: boolean): Promise<void> {
		const scrollTop = this.bodyEl.scrollTop;
		this.text = await this.app.vault.cachedRead(this.file);
		const lines = this.text.split("\n");
		const start = bodyStartLine(lines);
		const tasks = findTaskLines(lines, start);

		this.component.unload();
		this.component = new Component();
		this.component.load();
		this.bodyEl.empty();
		await MarkdownRenderer.render(this.app, lines.slice(start).join("\n"), this.bodyEl, this.file.path, this.component);

		// Matched to their lines in order. Checkboxes from an embedded note are
		// that note's, not this one's.
		const boxes = Array.from(this.bodyEl.querySelectorAll("input.task-list-item-checkbox")).filter(
			(box) => !box.closest(".internal-embed, .markdown-embed")
		) as HTMLInputElement[];
		const matched =
			boxes.length === tasks.length &&
			boxes.every((box, index) => {
				const item = box.closest("li");
				const shown = normalize(item ? ownText(item) : "").slice(0, 24);
				return normalize(lines[tasks[index].line]).includes(shown);
			});
		boxes.forEach((box, index) => {
			box.disabled = !matched;
			if (matched) this.wireCheckbox(box, tasks[index]);
		});
		this.noticeEl.setText(
			matched ? "" : "These checkboxes couldn't be matched to lines in the note — use Open note to check them off there."
		);
		this.showProgress(tasks);
		if (keepScroll) this.bodyEl.scrollTop = scrollTop;
	}

	private wireCheckbox(box: HTMLInputElement, task: TaskLine): void {
		box.addEventListener("click", (event) => {
			event.stopPropagation();
			// An undo of the last Check all / Uncheck all would now also reach
			// past this, so it's withdrawn.
			this.statusEl.empty();
			// Shown at once; written in click order. A checked mark of any kind
			// unchecks, as it does in the editor.
			const from = task.mark;
			const to = from === " " ? "x" : " ";
			task.mark = to;
			this.showMark(box, to);
			this.writes = this.writes.then(() => this.write(task.line, from, to));
		});
	}

	/** As Obsidian's own reading view shows a toggle: the mark itself on data-task, which themes style by. */
	private showMark(box: HTMLInputElement, mark: string): void {
		const checked = mark !== " ";
		box.checked = checked;
		const item = box.closest("li");
		if (!item) return;
		item.setAttribute("data-task", mark);
		if (checked) item.addClass("is-checked");
		else item.removeClass("is-checked");
	}

	private async write(line: number, from: string, to: string): Promise<void> {
		let stale = false;
		this.text = await this.app.vault.process(this.file, (data) => {
			const updated = setTaskMark(data, line, from, to);
			if (updated === null) stale = true;
			return updated ?? data;
		});
		const lines = this.text.split("\n");
		if (stale) await this.render(true);
		else this.showProgress(findTaskLines(lines, bodyStartLine(lines)));
	}

	/**
	 * Check all / Uncheck all: one write for the whole note, worked out from
	 * the note as it is at that moment, so it doesn't depend on matching the
	 * checkboxes shown to their lines. Offers an undo, since one click redoes
	 * a whole list.
	 */
	private setAll(done: boolean): void {
		this.writes = this.writes.then(async () => {
			const current = await this.app.vault.cachedRead(this.file);
			if (setAllTaskMarks(current, done).changes.length === 0) {
				this.statusEl.setText(done ? "Everything is already checked." : "Nothing is checked.");
				return;
			}
			let changes: MarkChange[] = [];
			this.text = await this.app.vault.process(this.file, (data) => {
				const result = setAllTaskMarks(data, done);
				changes = result.changes;
				return result.text;
			});
			await this.render(true);
			this.statusEl.empty();
			this.statusEl.appendText(`${done ? "Checked" : "Unchecked"} ${changes.length} — `);
			const undo = this.statusEl.createEl("button", { cls: "pivot-checklist__undo", text: "Undo" });
			undo.addEventListener("click", () => this.undo(changes));
		});
	}

	private undo(changes: MarkChange[]): void {
		this.statusEl.empty();
		this.writes = this.writes.then(async () => {
			this.text = await this.app.vault.process(this.file, (data) => revertMarks(data, changes));
			await this.render(true);
		});
	}

	private showProgress(tasks: TaskLine[]): void {
		const { done, total } = checklistProgress(tasks);
		this.countEl.setText(`${done}/${total}`);
		this.fillEl.style.width = `${total > 0 ? Math.round((done / total) * 100) : 0}%`;
	}
}

/**
 * A card's checklist progress bar (TaskNotes draws one for a task whose note
 * has checkboxes) opens the checklist popup, on a click or a double-click,
 * instead of whatever the card itself does on one.
 */
export function attachChecklistOpener(app: App, cardEl: HTMLElement, task: TaskInfo): void {
	const progress = cardEl.querySelector(".task-card__progress") as HTMLElement | null;
	if (!progress) return;
	progress.addClass("pivot-checklist-opener");
	const label = progress.getAttribute("aria-label");
	progress.setAttribute("aria-label", label ? `${label} — click to check off` : "Click to check off");
	progress.addEventListener("click", (event) => {
		event.preventDefault();
		event.stopPropagation();
		const file = app.vault.getAbstractFileByPath(task.path);
		if (file instanceof TFile) new ChecklistModal(app, file, task.title).open();
	});
	progress.addEventListener("dblclick", (event) => {
		event.preventDefault();
		event.stopPropagation();
	});
}
