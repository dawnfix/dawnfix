// `npx dawnfix init --tools parity,flare[,receipt]`: Parity, Flare and Receipt beside (or without)
// Dawnfix itself, on each platform. GitHub: a short caller of each reusable workflow, pinned like
// Dawnfix's own. GitLab: one include per template, each with its sha256 integrity. Bitbucket: the
// templates' custom pipelines in one bitbucket-pipelines.yml. Plus each tool's next steps. The
// GitLab and Bitbucket templates are bundled in at build time as their exact bytes.
import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { parse as parseYaml } from 'yaml';
import BB_FLARE_BYTES from '../../templates/bitbucket/bitbucket-pipelines-flare.yml';
import BB_PARITY_BYTES from '../../templates/bitbucket/bitbucket-pipelines-parity.yml';
import BB_MAIN_BYTES from '../../templates/bitbucket/bitbucket-pipelines.yml';
import GL_FLARE_BYTES from '../../templates/gitlab/dawnfix-flare.gitlab-ci.yml';
import GL_PARITY_BYTES from '../../templates/gitlab/dawnfix-parity.gitlab-ci.yml';
import GL_MAIN_BYTES from '../../templates/gitlab/dawnfix.gitlab-ci.yml';
import { providerOverrides } from './aws.mjs';
import { RAW, REPO_URL, TAG } from './version.mjs';

export const TOOLS = ['dawnfix', 'parity', 'flare', 'receipt'];
const NAMES = { dawnfix: 'Dawnfix', parity: 'Dawnfix Parity', flare: 'Dawnfix Flare', receipt: 'Dawnfix Receipt' };
/** Where each tool runs today; a missing peer is coming soon. */
export const RECEIPT_SOON = 'Receipt on GitLab CI and Bitbucket Pipelines is coming soon; today it runs on GitHub Actions '
  + '(the deploy cost comment on the deployed commit). Pick parity and flare here, or run init on a GitHub repo for receipt.';

/** --tools: a comma list of TOOLS, deduplicated in TOOLS order; '' when invalid (the caller says why). */
export function parseTools(text) {
  const items = String(text || '').split(',').map((s) => s.trim().toLowerCase()).filter(Boolean);
  if (!items.length || items.some((t) => !TOOLS.includes(t))) return null;
  return TOOLS.filter((t) => items.includes(t));
}

/* ---------- GitLab ---------- */

const GL = {
  dawnfix: { path: 'templates/gitlab/dawnfix.gitlab-ci.yml', bytes: GL_MAIN_BYTES },
  parity: { path: 'templates/gitlab/dawnfix-parity.gitlab-ci.yml', bytes: GL_PARITY_BYTES },
  flare: { path: 'templates/gitlab/dawnfix-flare.gitlab-ci.yml', bytes: GL_FLARE_BYTES },
};
const integrity = (bytes) => `sha256-${createHash('sha256').update(bytes).digest('base64')}`;
export const GITLAB_TEMPLATES = Object.fromEntries(Object.entries(GL).map(([k, v]) => [k, { path: v.path, url: `${RAW}/${v.path}`, integrity: integrity(v.bytes) }]));

/** The include lines for these tools, each pinned to this release with its integrity. */
export function gitlabIncludes(tools) {
  const lines = ['include:'];
  for (const t of tools) lines.push(`  - remote: ${GITLAB_TEMPLATES[t].url}`, `    integrity: ${GITLAB_TEMPLATES[t].integrity}`);
  return `${lines.join('\n')}\n`;
}

/** True when a .gitlab-ci.yml already includes this tool's template or defines its job. */
export function gitlabHas(text, tool) {
  const file = GL[tool].path.split('/').pop().replace(/\./g, '\\.');
  const job = tool === 'dawnfix' ? '(dawnfix-read|dawnfix-agent|dawnfix-publish|dawnfix-report)' : `dawnfix-${tool}`;
  return new RegExp(`templates/gitlab/${file}`).test(text) || new RegExp(`^${job}:`, 'm').test(text);
}

/** .gitlab-ci.yml for tools without Dawnfix itself (with it, gitlab.mjs's header comes first). */
export function renderGitlabToolsCi(tools) {
  return [
    `# ${tools.map((t) => NAMES[t]).join(' and ')} (${REPO_URL}), written by \`npx dawnfix init --host gitlab\`.`,
    `# The jobs are in the templates below, at release ${TAG}. integrity: GitLab fetches each template and`,
    '# refuses to run the pipeline unless the sha256 of its bytes equals this hash.',
    '# To upgrade, take the new include lines from `npx dawnfix@latest init --host gitlab --dry-run`.',
    ...(tools.includes('parity') ? ['# Parity runs in pipelines with DAWNFIX_PARITY=true (its schedule) and on pushes that change .parity.yml.'] : []),
    ...(tools.includes('flare') ? ['# Flare runs in pipelines with DAWNFIX_FLARE=true (its schedule).'] : []),
    gitlabIncludes(tools),
  ].join('\n');
}

/* ---------- Bitbucket ---------- */

const dec = (b) => new TextDecoder().decode(b);
const BB = { dawnfix: dec(BB_MAIN_BYTES), parity: dec(BB_PARITY_BYTES), flare: dec(BB_FLARE_BYTES) };
export const BITBUCKET_TEMPLATE_PATHS = {
  dawnfix: 'templates/bitbucket/bitbucket-pipelines.yml',
  parity: 'templates/bitbucket/bitbucket-pipelines-parity.yml',
  flare: 'templates/bitbucket/bitbucket-pipelines-flare.yml',
};

/** A tool template's custom pipeline, as lines under `pipelines:` > `custom:`. */
export function bitbucketBlock(tool) {
  const text = BB[tool];
  const i = text.indexOf('\n  custom:\n');
  return text.slice(i + '\n  custom:\n'.length).replace(/\n*$/, '\n');
}

/**
 * One bitbucket-pipelines.yml for these tools: the first one's template whole (Dawnfix's, when it
 * is one of them), then each other tool's custom pipeline under the same `custom:`, with a line
 * naming the template whose comments explain it.
 */
export function combineBitbucket(tools) {
  const [first, ...rest] = tools;
  let out = BB[first].replace(/\n*$/, '\n');
  for (const t of rest) {
    out += `    # ${NAMES[t]}: the comments of ${REPO_URL}/blob/${TAG}/${BITBUCKET_TEMPLATE_PATHS[t]} explain it.\n${bitbucketBlock(t)}`;
  }
  return out;
}

/** True when a bitbucket-pipelines.yml already defines this tool's custom pipeline. */
export function bitbucketHas(text, tool) {
  return new RegExp(`^ {4}dawnfix-${tool}:\\s*$`, 'm').test(text);
}

/* ---------- GitHub ---------- */

/** The caller of a tool's reusable workflow, pinned like Dawnfix's (ref + its tag as a comment). */
const PUBLIC_SUMMARY = '      summary-names: "false" # public repo: job summaries are public, so no key or secret names';

export function renderGithubToolCaller(tool, a, repo, { ref, comment }) {
  const uses = `    uses: dawnfix/dawnfix/.github/workflows/${tool}.yml@${ref}${comment}`;
  const ent = '      DAWNFIX_ENTERPRISE_KEY: ${{ secrets.DAWNFIX_ENTERPRISE_KEY }} # optional';
  const head = `# ${NAMES[tool]} (${REPO_URL}), written by \`npx dawnfix init --tools ${tool}\`. The job is in the reusable workflow below.`;
  if (tool === 'parity') {
    return [head, 'name: Dawnfix Parity', 'on:',
      '  schedule: [{ cron: "41 5 * * 1" }] # Mondays, before the 06:30 UTC digest',
      `  push: { branches: [${repo.branch}], paths: [".parity.yml"] }`, '  workflow_dispatch:',
      'permissions: { contents: read, id-token: write }', 'jobs:', '  parity:', uses, '    with:',
      `      left: ${a.parityLeft}`, `      right: ${a.parityRight}`,
      '      left-role-arn: ${{ vars.PARITY_LEFT_ROLE_ARN }}',
      '      right-role-arn: ${{ vars.PARITY_RIGHT_ROLE_ARN }} # unset: the left role reads both',
      ...(a.publicRepo ? [PUBLIC_SUMMARY] : []),
      '    secrets:', ent, ''].join('\n');
  }
  if (tool === 'flare') {
    return [head, 'name: Dawnfix Flare', 'on:', '  schedule: [{ cron: "17 5 * * *" }] # daily, before the 06:30 UTC digest',
      '  workflow_dispatch:', 'permissions: { contents: read }', 'jobs:', '  flare:', uses,
      ...(a.publicRepo ? ['    with:', PUBLIC_SUMMARY] : []), '    secrets:',
      '      FLARE_CLOUDFLARE_API_TOKEN: ${{ secrets.FLARE_CLOUDFLARE_API_TOKEN }}', ent, ''].join('\n');
  }
  return [head, 'name: Dawnfix Receipt', 'on:', '  deployment_status:', '  schedule: [{ cron: "17 9 * * *" }]',
    '  workflow_dispatch: { inputs: { sha: { required: true }, deployed-at: { required: true } } }',
    'permissions: { contents: write, deployments: read, id-token: write }', 'jobs:', '  receipt:', uses, '    with:',
    '      role-arn: ${{ vars.RECEIPT_ROLE_ARN }}', '    secrets:', ent, ''].join('\n');
}

export const githubToolFile = (tool) => `.github/workflows/dawnfix-${tool}.yml`;

/* ---------- .parity.yml ---------- */

/**
 * Which sources .parity.yml reads that return plain environment values: { exists, lambda, ecs }.
 * lambda/ecs: some environment configures it and does not skip it.
 */
export function paritySources(root) {
  const p = join(root, '.parity.yml');
  if (!existsSync(p)) return { exists: false, lambda: false, ecs: false };
  let doc;
  try {
    doc = parseYaml(readFileSync(p, 'utf8'));
  } catch {
    return { exists: true, lambda: true, ecs: true };
  }
  const envs = Object.values(doc?.environments || doc?.envs || {}).filter((e) => e && typeof e === 'object');
  const uses = (k) => envs.some((e) => e[k] && !(Array.isArray(e.skip) && e.skip.includes(k)));
  return { exists: true, lambda: uses('lambda'), ecs: uses('ecs') };
}

/* ---------- next steps ---------- */

const PARITY_CRON = '41 5 * * 1';
const FLARE_CRON = '17 5 * * *';

function parityRoleNotes(src, ciDefaultsOff) {
  // GitLab and Bitbucket roles read no Lambda or ECS environment values unless asked; GitHub's do.
  const out = [];
  const over = [];
  const flags = [];
  for (const [k, param, flag, what] of [['lambda', 'IncludeLambdaEnv', '--no-lambda-env', 'lambda:ListFunctions returns every function\'s environment values'],
    ['ecs', 'IncludeEcsEnv', '--no-ecs-env', 'ecs:DescribeTaskDefinition returns the containers\' plain environment values']]) {
    if (src[k]) {
      if (ciDefaultsOff) over.push(`${param}=true`);
      out.push(`   .parity.yml reads ${k}: ${what}, in plain text (IAM cannot filter them). Parity keeps names only,`,
        `   but the role can read them. Not acceptable? Leave ${k} out of .parity.yml (skip: [${k}]) and deploy with ${param}=false.`);
    } else {
      if (!ciDefaultsOff) over.push(`${param}=false`);
      flags.push(flag);
    }
  }
  return { notes: out, overrides: over.join(' '), flags: flags.join(' ') };
}

function verifyParity(arnVar, flags) {
  return [`   Check each role (with your own admin credentials):`,
    `   curl -fsSLO ${RAW}/infra/aws/verify_readonly.py && python3 verify_readonly.py "${arnVar}" --profile parity${flags ? ` ${flags}` : ''}`];
}

/** Parity's next steps, numbered from n. */
export function parityNextSteps(host, a, repo, n, env) {
  const src = paritySources(repo.root);
  const out = [];
  if (!src.exists) {
    out.push(`${n++}. .parity.yml: none yet. Write one first (${REPO_URL}/blob/${TAG}/parity/examples/.parity.yml, or the`,
      `   copy-paste prompt prompts/parity.md); the job runs \`parity validate\` before anything else.`,
      `   Environments compared: ${a.parityLeft} and ${a.parityRight} (--parity-left, --parity-right).`);
  }
  if (host === 'github') {
    const r = parityRoleNotes(src, false);
    const [org, name] = (repo.slug || 'OWNER/REPO').split('/');
    out.push(`${n++}. A read-only Parity role in each environment's AWS account (metadata only, never a value; trusts only`,
      `   ${org}/${name} on ${repo.branch}):`, `   curl -fsSLO ${RAW}/parity/iam/parity-role.yaml`,
      '   aws cloudformation deploy --template-file parity-role.yaml --stack-name dawnfix-parity \\',
      `     --capabilities CAPABILITY_NAMED_IAM --parameter-overrides GitHubOrg=${org} GitHubRepo=${name} Branch=${repo.branch}${r.overrides ? ` ${r.overrides}` : ''}`,
      ...r.notes,
      '   gh variable set PARITY_LEFT_ROLE_ARN --body "<RoleArn of the stack in the left account>"',
      '   gh variable set PARITY_RIGHT_ROLE_ARN --body "<RoleArn in the right account>"   # one account: skip this',
      ...verifyParity('<each RoleArn>', r.flags),
      `${n++}. Run it: commit ${githubToolFile('parity')}, then gh workflow run dawnfix-parity.yml`);
    return { lines: out, n };
  }
  const r = parityRoleNotes(src, true);
  if (host === 'gitlab') {
    const gl = repo.gitlab || { host: 'gitlab.com', path: 'GROUP/PROJECT' };
    const provider = providerOverrides({ oidcProvider: a.parityProvider }, { what: 'the GitLab OIDC provider', readme: `${REPO_URL}/blob/${TAG}/infra/aws/README.md` });
    out.push(`${n++}. A read-only Parity role in each environment's AWS account (metadata only, never a value; trusts only`,
      `   ${gl.path} on ${repo.branch}, keep it protected):`, `   curl -fsSLO ${RAW}/parity/iam/parity-role-gitlab.yaml`,
      '   aws cloudformation deploy --template-file parity-role-gitlab.yaml --stack-name dawnfix-parity \\',
      `     --capabilities CAPABILITY_NAMED_IAM --parameter-overrides ProjectPath=${gl.path} Branch=${repo.branch} \\`,
      `       ${provider.args}${r.overrides ? ` ${r.overrides}` : ''}`, ...provider.notes, ...r.notes,
      '   (Per account. The provider check above is for the account your credentials reach now.)',
      '   glab variable set PARITY_LEFT_ROLE_ARN --value "<RoleArn of the stack in the left account>"',
      '   glab variable set PARITY_RIGHT_ROLE_ARN --value "<RoleArn in the right account>"   # one account: skip this',
      ...(a.parityLeft !== 'dev' || a.parityRight !== 'prod'
        ? [`   glab variable set PARITY_LEFT --value ${a.parityLeft}; glab variable set PARITY_RIGHT --value ${a.parityRight}`] : []),
      ...verifyParity('<each RoleArn>', r.flags),
      `${n++}. The weekly schedule (the jobs run when DAWNFIX_PARITY is true, and on pushes that change .parity.yml):`,
      `   glab schedule create --cron "${PARITY_CRON}" --ref ${repo.branch} --description dawnfix-parity --variable "DAWNFIX_PARITY:true"`,
      '   (Pipeline variables must be allowed for maintainers: Settings > CI/CD > Variables.)',
      `   Optional, Enterprise: DAWNFIX_ENTERPRISE_KEY scoped to dawnfix-report sends the counts (dawnfix-parity-report).`);
    return { lines: out, n };
  }
  const bb = repo.bitbucket || { workspace: 'WORKSPACE', slug: 'REPO' };
  const full = `${bb.workspace}/${bb.slug}`;
  const provider = providerOverrides({ oidcProvider: a.parityProvider }, { what: "this workspace's OIDC provider", readme: `${REPO_URL}/blob/${TAG}/infra/aws/README.md` });
  out.push(`${n++}. The deployment environment dawnfix-parity (Repository settings > Deployments; any type). Its UUID:`,
    `   GET https://api.bitbucket.org/2.0/repositories/${full}/environments/ ("uuid" of dawnfix-parity, with braces).`,
    '   The role trusts only steps in that environment. Restrict it to your main branch (Deployment permissions,',
    '   Bitbucket Premium): without that, anyone with write access can run a branch pipeline in it.',
    `${n++}. A read-only Parity role in each environment's AWS account (metadata only, never a value):`,
    `   curl -fsSLO ${RAW}/parity/iam/parity-role-bitbucket.yaml`,
    '   aws cloudformation deploy --template-file parity-role-bitbucket.yaml --stack-name dawnfix-parity \\',
    `     --capabilities CAPABILITY_NAMED_IAM --parameter-overrides Workspace=${bb.workspace} WorkspaceUuid=<workspace UUID, no braces> \\`,
    `       RepositoryUuid='{<repository UUID>}' EnvironmentUuid='{<dawnfix-parity UUID>}' ${provider.args}${r.overrides ? ` ${r.overrides}` : ''}`,
    ...provider.notes, ...r.notes,
    '   Repository variables (not secured, not secrets): PARITY_LEFT_ROLE_ARN, PARITY_RIGHT_ROLE_ARN (one account: skip it)',
    ...(a.parityLeft !== 'dev' || a.parityRight !== 'prod' ? [`   and PARITY_LEFT=${a.parityLeft}, PARITY_RIGHT=${a.parityRight}`] : []),
    ...verifyParity('<each RoleArn>', r.flags),
    '   Optional, Enterprise: DAWNFIX_ENTERPRISE_KEY as a SECURED variable of dawnfix-parity sends the counts.',
    `${n++}. The weekly schedule: Repository settings > Pipelines > Schedules, branch ${repo.branch}, pipeline custom: dawnfix-parity`,
    '   (weekly). It never runs on a push: after a change to .parity.yml, run it by hand.');
  return { lines: out, n };
}

/** Flare's next steps, numbered from n. */
export function flareNextSteps(host, a, repo, n) {
  const token = [`   A read-only Cloudflare API token: ${REPO_URL}/blob/${TAG}/flare/README.md#token (Account and Zone`,
    '   read permissions only). Further accounts: FLARE_CLOUDFLARE_API_TOKEN_2 to _5.'];
  if (host === 'github') {
    return { lines: [`${n++}. Flare's secrets (gh asks for each value and does not echo it):`, ...token,
      '   gh secret set FLARE_CLOUDFLARE_API_TOKEN', '   gh secret set DAWNFIX_ENTERPRISE_KEY   # optional, Enterprise only',
      `${n++}. Run it: commit ${githubToolFile('flare')}, then gh workflow run dawnfix-flare.yml`], n };
  }
  if (host === 'gitlab') {
    return { lines: [`${n++}. Flare's token: masked, protected, scoped to the environment dawnfix-flare (only the dawnfix-flare job holds it).`,
      ...token,
      '   read -rs V && printf %s "$V" | glab variable set FLARE_CLOUDFLARE_API_TOKEN --masked --protected --scope dawnfix-flare; unset V',
      '   Optional, Enterprise: DAWNFIX_ENTERPRISE_KEY scoped to dawnfix-report sends the counts (dawnfix-flare-report).',
      `${n++}. The daily schedule (the jobs run when DAWNFIX_FLARE is true):`,
      `   glab schedule create --cron "${FLARE_CRON}" --ref ${repo.branch} --description dawnfix-flare --variable "DAWNFIX_FLARE:true"`], n };
  }
  return { lines: [`${n++}. The deployment environment dawnfix-flare (Repository settings > Deployments; any type), with SECURED`,
    '   variables: FLARE_CLOUDFLARE_API_TOKEN (and _2 to _5) and, optional, Enterprise only, DAWNFIX_ENTERPRISE_KEY.',
    ...token,
    `${n++}. The daily schedule: Repository settings > Pipelines > Schedules, branch ${repo.branch}, pipeline custom: dawnfix-flare.`,
    '   Secret-change tracking between runs is coming soon on Bitbucket (its caches are write-once); every other check runs.'], n };
}

/** Receipt's next steps (GitHub), numbered from n. */
export function receiptNextSteps(a, repo, n) {
  const [org, name] = (repo.slug || 'OWNER/REPO').split('/');
  return { lines: [`${n++}. The Cost Explorer read role (ce:GetCostAndUsage only; trusts only ${org}/${name}'s environment dawnfix-receipt):`,
    `   curl -fsSLO ${RAW}/receipt/iam/receipt-role.yaml`,
    '   aws cloudformation deploy --template-file receipt-role.yaml --stack-name dawnfix-receipt \\',
    `     --capabilities CAPABILITY_NAMED_IAM --parameter-overrides GitHubOrg=${org} GitHubRepo=${name}`,
    '   gh variable set RECEIPT_ROLE_ARN --body "<RoleArn of the stack>"',
    `${n++}. Commit ${githubToolFile('receipt')}: every successful production deploy gets its cost comment.`], n };
}
