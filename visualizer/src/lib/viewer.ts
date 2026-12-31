/**
 * What the inspector may offer to open. Reports are untrusted input: a link or a command is offered
 * only if it has exactly the shape mcap-trust writes (see links.py) and names the finding's recording.
 */

import { focusSide } from './model.ts';
import type { Finding, Report } from './schema.ts';

export interface ViewerActions {
  /** Deep link into Foxglove, rebuilt from checked parts. */
  foxglove: { href: string; loads: string } | null;
  commands: { foxglove: string; rerun: string } | null;
  /** The finding's own recording, if its path is safe to show and copy. */
  path: string | null;
  /** The report carries viewer data for this finding that was refused. */
  refused: boolean;
}

// Control characters end a line in a shell; bidi controls make text read differently than it runs.
const HIDDEN = /[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]/;

const web = (s: string | null): URL | null => {
  if (!s || HIDDEN.test(s)) return null;
  try {
    const u = new URL(s);
    return /^https?:$/.test(u.protocol) && u.hostname && !u.username && !u.password ? u : null;
  } catch {
    return null;
  }
};

/** The link links.foxglove() would write, or null if `f` carries anything else. */
export function foxgloveLink(f: Finding, artifact: string | null): ViewerActions['foxglove'] {
  const u = web(f.foxglove_url);
  const target = web(artifact);
  if (!u || !target || !f.time) return null;
  const q = u.searchParams;
  const same =
    u.origin === 'https://app.foxglove.dev' && u.pathname === '/~/view' && !u.hash && [...q.keys()].sort().join() === 'ds,ds.url,time' &&
    q.get('ds') === 'remote-file' && q.get('ds.url') === artifact && q.get('time') === f.time;
  if (!same) return null;
  const enc = encodeURIComponent;
  return { href: `https://app.foxglove.dev/~/view?ds=remote-file&ds.url=${enc(artifact!)}&time=${enc(f.time)}`, loads: target.host };
}

const name = (p: string) => p.split(/[\\/]/).pop()!;

/** The path inside a viewer command, if quoting leaves nothing for a shell to interpret. */
function quotedPath(cmd: string, openers: string): string | null {
  // PowerShell also accepts typographic quotes as quotes.
  if (HIDDEN.test(cmd) || /[\u2018-\u201f]/.test(cmd)) return null;
  const win = cmd.match(new RegExp(`^(?:${openers}) "([^"$\`%!]+)"$`)); // $ ` % ! act inside double quotes
  if (win) return win[1]!;
  const posix = cmd.match(new RegExp(`^(?:${openers}) '((?:[^']|'\\\\'')+)'$`));
  return posix ? posix[1]!.replaceAll("'\\''", "'") : null;
}

function commands(r: Report, path: string): ViewerActions['commands'] {
  const { foxglove, rerun } = r.viewer.local_commands;
  const a = quotedPath(foxglove, 'start ""|open|foxglove-studio');
  const b = quotedPath(rerun, 'rerun');
  // `start` and `open` launch whatever the extension says, so it has to be a recording.
  const ok = a !== null && a === b && /\.mcap$/i.test(a) && name(a) === name(path);
  return ok ? { foxglove, rerun } : null;
}

export function viewerActions(r: Report, f: Finding): ViewerActions {
  const raw = r.recordings[f.recording]?.path ?? null;
  const path = raw && !HIDDEN.test(raw) ? raw : null;
  // mcap-trust writes links and commands for the candidate of a diff only.
  if (f.recording !== focusSide(r)) return { foxglove: null, commands: null, path, refused: false };
  const link = foxgloveLink(f, r.viewer.artifact_url);
  const cmds = path ? commands(r, path) : null;
  return { foxglove: link, commands: cmds, path, refused: !cmds || (f.foxglove_url !== null && !link) };
}
