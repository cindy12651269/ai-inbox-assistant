import { Api } from "./api.ts";
import { Panel } from "./model.ts";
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
  await keepToTrustedPages();
  onSessionChange((now) => {
    watch(panel.sessionIs(now));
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
