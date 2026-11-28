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
