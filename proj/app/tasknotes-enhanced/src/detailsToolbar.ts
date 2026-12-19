import { App, Menu, setIcon } from "obsidian";

/**
 * A formatting toolbar above the details editor in TaskNotes' task modal —
 * the markdown "ribbon" a regular note gets from a toolbar plugin, which only
 * attaches to full editor tabs, not to an editor embedded in a modal.
 *
 * Every button runs one of Obsidian's own editor commands (the same ones
 * behind Ctrl+B, Ctrl+I, ...). That works because TaskNotes makes its details
 * editor the workspace's active editor whenever it has focus, which is what
 * those commands act on. Buttons keep the focus (and selection) in the editor
 * when clicked, and a button whose command this Obsidian doesn't have isn't
 * shown.
 */

/** TaskNotes' wrapper around the details editor in its task modal. */
const DETAILS_EDITOR_SELECTOR = ".tn-task-modal__markdown-editor--details";
const INSTALLED_ATTR = "data-pivot-toolbar";

type ToolbarItem =
	| { icon: string; title: string; command: string }
	| { icon: string; title: string; menu: { title: string; command: string }[] };

const ITEMS: (ToolbarItem | "|")[] = [
	{
		icon: "heading",
		title: "Heading",
		menu: [
			{ title: "Heading 1", command: "editor:set-heading-1" },
			{ title: "Heading 2", command: "editor:set-heading-2" },
			{ title: "Heading 3", command: "editor:set-heading-3" },
			{ title: "Heading 4", command: "editor:set-heading-4" },
			{ title: "Normal text", command: "editor:set-heading-0" },
		],
	},
	"|",
	{ icon: "bold", title: "Bold", command: "editor:toggle-bold" },
	{ icon: "italic", title: "Italic", command: "editor:toggle-italics" },
	{ icon: "strikethrough", title: "Strikethrough", command: "editor:toggle-strikethrough" },
	{ icon: "highlighter", title: "Highlight", command: "editor:toggle-highlight" },
	{ icon: "code", title: "Inline code", command: "editor:toggle-code" },
	"|",
	{ icon: "list", title: "Bulleted list", command: "editor:toggle-bullet-list" },
	{ icon: "list-ordered", title: "Numbered list", command: "editor:toggle-numbered-list" },
	{ icon: "list-checks", title: "Checklist", command: "editor:toggle-checklist-status" },
	{ icon: "indent", title: "Indent", command: "editor:indent-list" },
	{ icon: "outdent", title: "Outdent", command: "editor:unindent-list" },
	"|",
	{ icon: "quote", title: "Quote", command: "editor:toggle-blockquote" },
	{ icon: "link", title: "Link", command: "editor:insert-link" },
	{ icon: "table", title: "Table", command: "editor:insert-table" },
	{ icon: "minus", title: "Divider", command: "editor:insert-horizontal-rule" },
];

type CommandsLike = {
	commands?: Record<string, unknown>;
	executeCommandById?(id: string): boolean;
};

function commandsOf(app: App): CommandsLike {
	return (app as unknown as { commands?: CommandsLike }).commands ?? {};
}

function hasCommand(app: App, id: string): boolean {
	return commandsOf(app).commands?.[id] !== undefined;
}

/** Runs `command` against the details editor in `host`, giving it focus first if a click took it away. */
function runInEditor(app: App, host: HTMLElement, command: string): void {
	const content = host.querySelector<HTMLElement>(".cm-content");
	if (content && !host.contains(document.activeElement)) content.focus();
	commandsOf(app).executeCommandById?.(command);
}

function buildToolbar(app: App, host: HTMLElement): HTMLElement {
	const bar = createDiv({ cls: "pivot-details-toolbar" });
	let pendingSeparator = false;
	for (const item of ITEMS) {
		if (item === "|") {
			pendingSeparator = bar.childElementCount > 0;
			continue;
		}
		const available = "menu" in item ? item.menu.filter((entry) => hasCommand(app, entry.command)) : [];
		if ("command" in item ? !hasCommand(app, item.command) : available.length === 0) continue;
		if (pendingSeparator) bar.createSpan({ cls: "pivot-details-toolbar__separator" });
		pendingSeparator = false;

		const button = bar.createEl("button", { cls: "pivot-details-toolbar__button clickable-icon" });
		button.setAttribute("aria-label", item.title);
		button.setAttribute("type", "button");
		setIcon(button, item.icon);
		// Keep focus — and so the selection — in the editor.
		button.addEventListener("mousedown", (event) => event.preventDefault());
		button.addEventListener("click", (event) => {
			event.preventDefault();
			if ("command" in item) {
				runInEditor(app, host, item.command);
				return;
			}
			const menu = new Menu();
			for (const entry of available) {
				menu.addItem((menuItem) => menuItem.setTitle(entry.title).onClick(() => runInEditor(app, host, entry.command)));
			}
			const rect = button.getBoundingClientRect();
			menu.showAtPosition({ x: rect.left, y: rect.bottom });
		});
	}
	return bar;
}

/** Puts a toolbar above every details editor under `root` that doesn't have one yet. */
function installIn(app: App, root: ParentNode): void {
	for (const host of Array.from(root.querySelectorAll<HTMLElement>(DETAILS_EDITOR_SELECTOR))) {
		if (host.hasAttribute(INSTALLED_ATTR) || !host.parentElement) continue;
		host.setAttribute(INSTALLED_ATTR, "");
		host.parentElement.insertBefore(buildToolbar(app, host), host);
	}
}

/**
 * Watches for TaskNotes' task modal and gives its details editor a toolbar.
 * Modals are added straight to <body>, so only that is watched all the time;
 * each modal is then watched on its own while open, since the details editor
 * can appear inside it later (an expanded section, a switched layout).
 * Returns the function that stops all of it.
 */
export function installDetailsToolbar(app: App, enabled: () => boolean): () => void {
	const modalObservers = new Map<Element, MutationObserver>();
	const watchModal = (modal: Element) => {
		if (modalObservers.has(modal) || !enabled()) return;
		installIn(app, modal);
		const observer = new MutationObserver(() => installIn(app, modal));
		observer.observe(modal, { childList: true, subtree: true });
		modalObservers.set(modal, observer);
	};
	const bodyObserver = new MutationObserver((mutations) => {
		for (const mutation of mutations) {
			mutation.addedNodes.forEach((node) => {
				if (node instanceof HTMLElement && node.classList.contains("modal-container")) watchModal(node);
			});
			mutation.removedNodes.forEach((node) => {
				const observer = modalObservers.get(node as Element);
				observer?.disconnect();
				modalObservers.delete(node as Element);
			});
		}
	});
	bodyObserver.observe(document.body, { childList: true });
	document.body.querySelectorAll(":scope > .modal-container").forEach(watchModal);
	return () => {
		bodyObserver.disconnect();
		modalObservers.forEach((observer) => observer.disconnect());
		modalObservers.clear();
		document.querySelectorAll(".pivot-details-toolbar").forEach((bar) => bar.remove());
		document.querySelectorAll(`[${INSTALLED_ATTR}]`).forEach((host) => host.removeAttribute(INSTALLED_ATTR));
	};
}
