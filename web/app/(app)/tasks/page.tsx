import { read } from "@/lib/api";
import { formatTime, words } from "@/lib/format";
import type { Task } from "@/lib/types";

const LIMIT = 100;

/** The open tasks, newest first. Read only: a task is added by the triage flow or in the extension. */
export default async function TasksPage() {
  const tasks = await read<Task[]>(`/tasks?status=open&limit=${LIMIT}`);
  return (
    <>
      <h1 className="text-xl font-semibold">Open tasks</h1>
      {!tasks.ok ? (
        <p role="alert" className="mt-4">
          {tasks.message}
        </p>
      ) : tasks.data.length === 0 ? (
        <p className="mt-4 text-muted-foreground">Nothing here.</p>
      ) : (
        <ul aria-label="Open tasks" className="mt-4 divide-y rounded-md border">
          {tasks.data.map((task) => (
            <li key={task.id} className="p-3">
              <span className="block font-medium break-words">{task.title}</span>
              <span className="block text-sm text-muted-foreground">
                Urgency: {words(task.urgency)} · {words(task.kind)} · {formatTime(task.created_at)}
              </span>
            </li>
          ))}
        </ul>
      )}
      {tasks.ok && tasks.data.length === LIMIT && (
        <p className="mt-4 text-sm text-muted-foreground">Only the newest {LIMIT} are shown.</p>
      )}
    </>
  );
}
