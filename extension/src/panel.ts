import { Api } from "./api.ts";
import { Panel } from "./model.ts";
import { onShortcut, shortcut, thisWindow } from "./screen.ts";
import { Session } from "./session.ts";
import { browserStore, keepToTrustedPages, onSessionChange } from "./store.ts";
import { View } from "./view.ts";

function part(id: string): HTMLElement {
  const element = document.getElementById(id);
  if (element === null) throw new Error(`panel.html has no #${id}`);
  return element;
}

const session = new Session(CONFIG, browserStore);
const panel = new Panel(session, new Api(CONFIG.apiUrl, session), () => {
  view.render();
});
const view = new View(panel, CONFIG.webUrl, part("main"), part("notice"));

watch(start());

async function start(): Promise<void> {
  // Together and before anything is shown: a later redraw could drop what is being typed.
  const [window, keys] = await Promise.all([thisWindow(), shortcut(), keepToTrustedPages()]);
  view.shortcut = keys;
  onSessionChange((now) => {
    watch(panel.sessionIs(now));
  });
  onShortcut(window, (take) => {
    watch(panel.takePicture(take));
  });
  view.render();
  await panel.sessionIs(await browserStore.read());
}

/** Nothing of an error is logged but this: it could hold text of an email. */
function watch(work: Promise<void>): void {
  work.catch(() => {
    console.error("The panel failed.");
  });
}
