/**
 * Long-press on a touch screen and right-click with a mouse both call
 * `handler`. Touch needs its own timer: iOS doesn't send contextmenu for a
 * long press. The click that ends a long press is swallowed, so the element's
 * own tap action doesn't run as well.
 */
const LONG_PRESS_MS = 500;
const MOVE_TOLERANCE_PX = 10;

export function onLongPress(el: HTMLElement, handler: (x: number, y: number) => void): void {
	let timer: ReturnType<typeof setTimeout> | null = null;
	let startX = 0;
	let startY = 0;
	let fired = false;

	const cancel = () => {
		if (timer !== null) clearTimeout(timer);
		timer = null;
	};
	// Android sends contextmenu for a long press as well as our timer firing;
	// whichever comes first wins.
	const fire = (x: number, y: number) => {
		cancel();
		if (fired) return;
		fired = true;
		handler(x, y);
	};

	el.addEventListener("pointerdown", (event) => {
		fired = false;
		if (event.pointerType === "mouse") return;
		startX = event.clientX;
		startY = event.clientY;
		cancel();
		timer = setTimeout(() => fire(startX, startY), LONG_PRESS_MS);
	});
	el.addEventListener("pointermove", (event) => {
		if (Math.hypot(event.clientX - startX, event.clientY - startY) > MOVE_TOLERANCE_PX) cancel();
	});
	// Scrolling takes the pointer over, which cancels the press too.
	el.addEventListener("pointerup", cancel);
	el.addEventListener("pointercancel", cancel);
	el.addEventListener("contextmenu", (event) => {
		event.preventDefault();
		event.stopPropagation();
		fire(event.clientX, event.clientY);
	});
	el.addEventListener(
		"click",
		(event) => {
			if (!fired) return;
			fired = false;
			event.preventDefault();
			event.stopImmediatePropagation();
		},
		true
	);
}
