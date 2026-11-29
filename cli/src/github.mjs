// What init and doctor ask GitHub, read-only: the commit of this release's tag (git ls-remote)
// and the repo's OIDC subject format (gh api). Both are skipped with DAWNFIX_OFFLINE=1, and
// any failure is an answer of "unknown", never an error.
import { execFileSync } from 'node:child_process';
import { REPO_URL, TAG } from './version.mjs';

/** The immutable OIDC subject prefix GitHub reports: repo:OWNER@OWNER_ID/REPO@REPO_ID. */
export const SUBJECT_PREFIX = /^repo:[A-Za-z0-9][A-Za-z0-9-]{0,38}@[0-9]{1,20}\/[A-Za-z0-9_.-]{1,100}@[0-9]{1,20}$/;

export const offline = (env) => (env || process.env).DAWNFIX_OFFLINE === '1';

/** The commit SHA the release tag points at on github.com/dawnfix/dawnfix, or '' when unknown. */
export function releaseSha(env = process.env, tag = TAG) {
  if (offline(env)) return '';
  try {
    const out = execFileSync('git', ['ls-remote', '--tags', `${REPO_URL}.git`, `refs/tags/${tag}`, `refs/tags/${tag}^{}`], {
      encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 15000, env: { ...env, GIT_TERMINAL_PROMPT: '0' },
    });
    const rows = out.trim().split('\n').map((l) => l.split('\t'));
    // An annotated tag lists the tag object and, as ^{}, the commit: callers need the commit.
    const row = rows.find(([, r]) => r === `refs/tags/${tag}^{}`) || rows.find(([, r]) => r === `refs/tags/${tag}`);
    return row && /^[0-9a-f]{40}$/.test(row[0]) ? row[0] : '';
  } catch {
    return '';
  }
}

/**
 * The release tag (vX.Y.Z) of dawnfix/dawnfix whose commit is `sha`: { tag } when found,
 * { tag: '' } when the tags were read and none points at it (a fork-network or other commit
 * GitHub also serves under dawnfix/dawnfix), or { unknown: why } when they could not be read.
 */
export function releaseTagOf(sha, env = process.env) {
  if (offline(env)) return { unknown: 'offline' };
  try {
    const out = execFileSync('git', ['ls-remote', '--tags', `${REPO_URL}.git`, 'refs/tags/v*'], {
      encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 15000, env: { ...env, GIT_TERMINAL_PROMPT: '0' },
    });
    const commits = new Map(); // tag -> commit (the peeled ^{} line wins over an annotated tag object)
    for (const line of out.trim().split('\n')) {
      const [obj, ref] = line.split('\t');
      const m = /^refs\/tags\/(v\d+\.\d+\.\d+)(\^\{\})?$/.exec(ref || '');
      if (!m || !/^[0-9a-f]{40}$/.test(obj)) continue;
      if (m[2] || !commits.has(m[1])) commits.set(m[1], obj);
    }
    if (!commits.size) return { unknown: 'no release tags read' };
    for (const [tag, commit] of commits) if (commit === sha) return { tag };
    return { tag: '' };
  } catch {
    return { unknown: 'git ls-remote failed' };
  }
}

/** 'public', 'private' or 'internal' from gh api repos/SLUG, or '' when unknown (offline, no gh, no access). */
export function repoVisibility(slug, { cwd, env } = {}) {
  if (!slug || offline(env)) return '';
  const r = ghJson(['api', `repos/${slug}`], cwd, env);
  if (!r.ok) return '';
  const vis = String(r.value?.visibility || (r.value?.private === false ? 'public' : r.value?.private ? 'private' : ''));
  return ['public', 'private', 'internal'].includes(vis) ? vis : '';
}

/** What a public repository makes public; printed by init and doctor (security review 29 Nov 2026, M3). */
export const PUBLIC_REPO_WARNING = 'is a PUBLIC repository: anything Dawnfix writes there is public too: the findings artifact '
  + '(redacted log samples, routes, alarm names), the issues and draft PRs the agent writes about production errors, and the '
  + 'Parity and Flare job summaries (key, parameter and secret names). init turns off the findings artifact '
  + '(upload-findings: false) and names in summaries (summary-names: false); a private repository is safer';

function ghJson(args, cwd, env) {
  try {
    const out = execFileSync('gh', args, { cwd, env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], timeout: 20000 });
    return { ok: true, value: JSON.parse(out) };
  } catch (e) {
    return { ok: false, why: e.code === 'ENOENT' ? 'gh is not installed' : String(e.stderr || e.message).trim().split('\n')[0] || 'gh failed' };
  }
}

/**
 * How GitHub builds the `sub` of this repo's OIDC tokens (gh api .../oidc/customization/sub):
 *   { kind: 'default' }                       repo:OWNER/REPO:...
 *   { kind: 'immutable', prefix }             repo:OWNER@ID/REPO@ID:... (the role's SubjectPrefix)
 *   { kind: 'custom', keys }                  include_claim_keys: the template's trust cannot match
 *   { kind: 'unknown', why }                  gh missing, signed out, no access, offline
 */
export function oidcSubject(slug, { cwd, env } = {}) {
  if (!slug) return { kind: 'unknown', why: 'no GitHub remote' };
  if (offline(env)) return { kind: 'unknown', why: 'offline' };
  const r = ghJson(['api', `repos/${slug}/actions/oidc/customization/sub`], cwd, env);
  if (!r.ok) return { kind: 'unknown', why: r.why };
  const j = r.value || {};
  if (j.use_default === false && Array.isArray(j.include_claim_keys) && j.include_claim_keys.length) {
    return { kind: 'custom', keys: j.include_claim_keys.map(String) };
  }
  if (j.use_immutable_subject !== true) return { kind: 'default' };
  if (typeof j.sub_claim_prefix === 'string' && SUBJECT_PREFIX.test(j.sub_claim_prefix)) {
    return { kind: 'immutable', prefix: j.sub_claim_prefix };
  }
  // Immutable but no prefix in the answer: build it from the ids.
  const repo = ghJson(['api', `repos/${slug}`], cwd, env);
  const prefix = repo.ok && `repo:${repo.value?.owner?.login}@${repo.value?.owner?.id}/${repo.value?.name}@${repo.value?.id}`;
  return prefix && SUBJECT_PREFIX.test(prefix) ? { kind: 'immutable', prefix } : { kind: 'unknown', why: 'immutable subject, but its prefix could not be read' };
}
