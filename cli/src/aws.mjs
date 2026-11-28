// What init and doctor ask AWS, read-only and with the user's own credentials: whether the
// account already holds the CI host's OIDC provider (iam list-open-id-connect-providers), so
// the stack command can reuse it instead of failing on a second one. Skipped with
// DAWNFIX_OFFLINE=1; any failure (no aws CLI, no credentials, no permission) is "unknown".
import { execFileSync } from 'node:child_process';
import { offline } from './github.mjs';

/** The issuer of each CI host's OIDC tokens, as IAM names the provider (no https://). */
export const GITHUB_ISSUER = 'token.actions.githubusercontent.com';
export const GITLAB_ISSUER = 'gitlab.com';
export const bitbucketIssuer = (workspace) => `api.bitbucket.org/2.0/workspaces/${workspace}/pipelines-config/identity/oidc`;

/**
 * { kind: 'exists', arn } | { kind: 'none' } | { kind: 'unknown', why }
 * for the provider of `issuer` in the account the user's AWS credentials reach.
 */
export function oidcProvider(issuer, { env = process.env, cwd } = {}) {
  if (offline(env)) return { kind: 'unknown', why: 'offline' };
  let out;
  try {
    out = execFileSync('aws', ['iam', 'list-open-id-connect-providers', '--output', 'json'], {
      cwd, env: { ...env, AWS_PAGER: '' }, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], timeout: 20000,
    });
  } catch (e) {
    return { kind: 'unknown', why: e.code === 'ENOENT' ? 'the aws CLI is not installed' : String(e.stderr || e.message).trim().split('\n')[0] || 'aws failed' };
  }
  let list;
  try {
    list = JSON.parse(out).OpenIDConnectProviderList;
  } catch {
    return { kind: 'unknown', why: 'unreadable answer from aws' };
  }
  if (!Array.isArray(list)) return { kind: 'unknown', why: 'unreadable answer from aws' };
  const arn = list.map((p) => String(p?.Arn || '')).find((a) => /^arn:aws[a-z-]*:iam::\d{12}:oidc-provider\//.test(a) && a.endsWith(`:oidc-provider/${issuer}`));
  return arn ? { kind: 'exists', arn } : { kind: 'none' };
}

/** The role name for the stack: the one in --aws-role-arn when given, else the default. */
export function roleNameOf(a, fallback) {
  const m = /:role\/(?:[\w+=,.@-]+\/)*([\w+=,.@-]+)$/.exec(a.awsRoleArn || '');
  return m ? m[1] : fallback;
}

/**
 * The provider part of the stack's --parameter-overrides and the line under it:
 * the existing provider when the account has one, else CreateOIDCProvider=true.
 */
export function providerOverrides(a, { what, readme }) {
  const p = a.oidcProvider || { kind: 'unknown' };
  if (p.kind === 'exists') {
    return { args: `CreateOIDCProvider=false ExistingOIDCProviderArn=${p.arn}`,
      notes: [`   (The account your AWS credentials reach has ${what} already, ${p.arn}:`,
        '   the stack trusts it instead of creating a second one, which AWS would refuse.)'] };
  }
  if (p.kind === 'none') {
    return { args: 'CreateOIDCProvider=true',
      notes: [`   (${what[0].toUpperCase()}${what.slice(1)} is not in the account your AWS credentials reach yet`,
        '   (aws iam list-open-id-connect-providers): the stack creates it.)'] };
  }
  // Not checked (offline, no aws CLI or credentials): the 0.5.1 wording, and how to check.
  return { args: 'CreateOIDCProvider=true', notes: [
    `   (The account has ${what} already? aws iam list-open-id-connect-providers shows it. Then`,
    `   CreateOIDCProvider=false and ExistingOIDCProviderArn=<its ARN>: ${readme})`] };
}
