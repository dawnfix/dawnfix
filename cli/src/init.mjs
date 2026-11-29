// npx dawnfix init: writes .dawnfix.yml and a short caller of the reusable workflow (GitHub),
// or a .gitlab-ci.yml that includes the release's template (GitLab), or bitbucket-pipelines.yml
// (Bitbucket, the release's template), after showing them in full. Never asks for, reads or writes a secret: it prints the `gh secret set` (or
// `glab variable set`) lines for the user to run.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { createInterface } from 'node:readline/promises';
import { parseArgs } from 'node:util';
import { parse as parseYaml } from 'yaml';
import CONFIG_SCHEMA from '../../core/schema/config.schema.json';
import { BB_DIAGNOSE_ONLY, BB_FIX_REFUSED, bitbucketNextSteps, FILE as BB_FILE, hasDawnfix as bbHasDawnfix, snippet as bbSnippet, TEMPLATE as BB_TEMPLATE } from './bitbucket.mjs';
import { gitlabNextSteps, hasDawnfix, includeSnippet, renderGitlabCi } from './gitlab.mjs';
import { GITHUB_ISSUER, GITLAB_ISSUER, bitbucketIssuer, oidcProvider, providerOverrides, roleNameOf } from './aws.mjs';
import { oidcSubject, PUBLIC_REPO_WARNING, releaseSha, repoVisibility, SUBJECT_PREFIX } from './github.mjs';
import { detectCommands, detectRepo } from './repo.mjs';
import { scopeOverrides, sharedAccountNote, verifyLines } from './scope.mjs';
import { checkTarget, safeWrite, UnsafePath } from './safe-write.mjs';
import { validate } from './schema.mjs';
import {
  bitbucketBlock, bitbucketHas, combineBitbucket, flareNextSteps, githubToolFile, gitlabHas, gitlabIncludes, parityNextSteps,
  parseTools, receiptNextSteps, RECEIPT_SOON, renderGithubToolCaller, renderGitlabToolsCi, TOOLS,
} from './tools.mjs';
import { MAJOR_REF, RAW, REPO_URL, TAG, VERSION } from './version.mjs';

export const INIT_HELP = `Usage: dawnfix init [options]

Sets Dawnfix up in the git repo you are in: shows .dawnfix.yml and
.github/workflows/dawnfix.yml (GitHub), .gitlab-ci.yml (GitLab) or
bitbucket-pipelines.yml (Bitbucket) in full, writes them
when you confirm (or with --yes), and prints the commands you run next (the read-only
cloud role, gh secret set or glab variable set). It never asks for a secret and never
writes one.

GitLab: .gitlab-ci.yml includes the template of this release, pinned with its sha256
integrity. An existing .gitlab-ci.yml is never changed (not even with --force): init
writes .dawnfix.yml and prints the include lines to paste.

Bitbucket: bitbucket-pipelines.yml is the template of this release (a custom pipeline
"dawnfix" for a schedule; Bitbucket has no remote include). An existing
bitbucket-pipelines.yml is never changed (not even with --force): init writes .dawnfix.yml
and prints the part to merge into it.

Parity, Flare and Receipt (--tools): their CI setup beside Dawnfix's, or alone. GitHub: a
caller of each reusable workflow. GitLab: one more include each (dawnfix-parity, dawnfix-flare
jobs), pinned with its integrity. Bitbucket: one more custom pipeline each (dawnfix-parity,
dawnfix-flare) in the same file. Receipt on GitLab and Bitbucket is coming soon.

Options:
  --host github|gitlab|bitbucket
                             Where the repo and CI are (default github; gitlab or
                             bitbucket when origin is a GitLab or bitbucket.org remote)
  --platform github|gitlab|bitbucket
                             The same as --host
  --tools LIST               What to set up, comma separated: ${TOOLS.join(', ')} (default
                             dawnfix; asked in a terminal). E.g. --tools parity,flare
  --parity-left ENV          Parity: the left environment of .parity.yml (default dev)
  --parity-right ENV         Parity: the right environment of .parity.yml (default prod)
  --cloud aws|gcp            Where the logs are (asked if missing; default aws)
  --aws-region REGION        Region of the log groups (default us-east-1)
  --log-group NAME           CloudWatch log group to watch (repeatable). The role's log group
                             patterns (LogGroupPrefix, LogGroupPrefix2-4) cover exactly these
  --alarms / --no-alarms     Also report CloudWatch alarms in ALARM (default: on when there is
                             no log group and no --alb). Without --alarm-prefix that is EVERY
                             alarm in the account: in an account shared with other
                             environments, pass --alarm-prefix or --no-alarms
  --alarm-prefix PREFIX      Only alarms whose name starts with PREFIX (turns --alarms on)
  --alb PATTERN              Load balancer 5xx, e.g. "app/my-lb/*" (load balancer and metric
                             reads cannot be scoped in IAM: account-wide)
  --aws-role-arn ARN         The read-only role, if it exists already (else a repo variable);
                             written as role: in .dawnfix.yml and as aws-role-arn in the workflow;
                             its name is the stack's RoleName
  --subject-prefix PREFIX    GitHub's immutable OIDC subject, repo:OWNER@ID/REPO@ID (init reads
                             it with gh when it can; it goes into the role's SubjectPrefix)
  --phi-mode                 phi_mode: true (no log text in issues, PRs or the digest)
  --fix-prs-per-day N        limits.fix_prs_per_day (default 3)
  --gcp-project ID           GCP project whose Cloud Logging is read
  --gcp-wif-provider NAME    Workload identity provider, if it exists already (else a repo variable)
  --autonomy LEVEL           diagnose | plan | draft-pr (default diagnose: issues only;
                             on Bitbucket Cloud diagnose is the only mode)
  --self-hosted-runner       Bitbucket: the agent step runs on a self-hosted runner where
                             Claude Code's sandbox can start, so plan and draft-pr are allowed
  --test-command CMD         The one command the fix agent may run (plan, draft-pr)
  --install-command CMD      Installs dependencies before the fix agent runs (plan, draft-pr)
  --node-version VERSION     Node.js for the fix job, e.g. 22 (default: .nvmrc, .node-version or
                             package.json engines.node of the repo, else the runner's Node)
  --schedule CRON            When the read job runs (default "17 * * * *", hourly)
  --ref REF                  Ref of dawnfix/dawnfix to call (GitHub). Default: this release,
                             ${TAG}, as its commit SHA (read with git ls-remote; the tag when
                             offline). ${MAJOR_REF} follows every ${MAJOR_REF}.x release, a moving tag: opt in only
  --enterprise               Also send closed-PR events (hosted PR tracking, Enterprise key; GitHub)
  --dir DIR                  The repo (default: the current directory)
  --yes, -y                  Write without asking
  --dry-run                  Show the files and the next steps; write nothing
  --force                    Replace files that exist
  -h, --help                 This help

DAWNFIX_OFFLINE=1 skips the three read-only lookups (git ls-remote of the release tag, gh api
of the repo's OIDC subject format, aws iam list-open-id-connect-providers with your own AWS
credentials, which picks CreateOIDCProvider or ExistingOIDCProviderArn for the role's stack).
`;

const OPTIONS = {
  host: { type: 'string' },
  platform: { type: 'string' },
  tools: { type: 'string' },
  'parity-left': { type: 'string' },
  'parity-right': { type: 'string' },
  cloud: { type: 'string' },
  'aws-region': { type: 'string' },
  'log-group': { type: 'string', multiple: true },
  alarms: { type: 'boolean' },
  'no-alarms': { type: 'boolean' },
  'aws-role-arn': { type: 'string' },
  'alarm-prefix': { type: 'string' },
  alb: { type: 'string' },
  'subject-prefix': { type: 'string' },
  'phi-mode': { type: 'boolean' },
  'fix-prs-per-day': { type: 'string' },
  'gcp-project': { type: 'string' },
  'gcp-wif-provider': { type: 'string' },
  autonomy: { type: 'string' },
  'test-command': { type: 'string' },
  'install-command': { type: 'string' },
  'node-version': { type: 'string' },
  schedule: { type: 'string' },
  ref: { type: 'string' },
  enterprise: { type: 'boolean' },
  dir: { type: 'string' },
  yes: { type: 'boolean', short: 'y' },
  'dry-run': { type: 'boolean' },
  force: { type: 'boolean' },
  'self-hosted-runner': { type: 'boolean' },
  help: { type: 'boolean', short: 'h' },
};

const q = (s) => JSON.stringify(String(s));

export function renderConfig(a) {
  const lines = [
    '# .dawnfix.yml: what Dawnfix watches and what it may do. Written by `npx dawnfix init`.',
    `# Every key: ${REPO_URL}/blob/${TAG}/templates/dawnfix.yml`,
    '# Check it with: npx dawnfix doctor',
    'version: 1',
    '',
    '# diagnose: an issue per new error | plan: an issue with the planned fix | draft-pr: draft PRs.',
    `autonomy: ${a.autonomy}`,
    '',
    a.host === 'gitlab'
      ? '# Keep it equal to the cron of the GitLab pipeline schedule. Off the hour.'
      : a.host === 'bitbucket'
        ? '# Keep it equal to the Bitbucket pipeline schedule (custom: dawnfix). Off the hour.'
        : '# Keep it equal to the cron in .github/workflows/dawnfix.yml. Off the hour.',
    `schedule: ${q(a.schedule)}`,
    '',
    'sources:',
  ];
  if (a.cloud === 'aws') {
    lines.push('  - aws:');
    if (a.awsRoleArn) lines.push(`      role: ${q(a.awsRoleArn)}   # the read-only role (the workflow assumes it)`);
    lines.push(`      region: ${a.awsRegion}`);
    if (a.logGroups.length) lines.push('      log_groups:', ...a.logGroups.map((g) => `        - ${q(g)}`));
    if (a.alarms && a.alarmPrefix) {
      lines.push('      alarms: true                 # alarms currently in ALARM, only these:', `      alarm_prefix: ${q(a.alarmPrefix)}`);
    } else if (a.alarms) {
      lines.push('      alarms: true                 # EVERY alarm in ALARM in the account; alarm_prefix narrows it');
    }
    if (a.alb) lines.push(`      alb: ${q(a.alb)}             # 5xx of matching load balancers and their target groups`);
  } else {
    lines.push('  - gcp:', `      project: ${a.gcpProject}`, "      filter: 'severity>=ERROR'");
  }
  if (a.testCommand) {
    lines.push('', '# The one command the fix agent may run (its only shell permission). Plain words only.',
      'test:', `  command: ${q(a.testCommand)}`);
  }
  lines.push('', 'limits:', `  fix_prs_per_day: ${a.fixPrsPerDay}   # the fix job opens at most this many PRs per UTC day`);
  lines.push('', '# true: no log text anywhere (issues, PRs, digest); only fingerprints, counts, route templates.',
    `phi_mode: ${a.phiMode ? 'true' : 'false'}`);
  lines.push('', 'report:', `  issues: ${a.host === 'github' ? 'github' : 'host'}`, '');
  return lines.join('\n');
}

/** The ref the caller uses and its trailing comment: the release's commit SHA # tag, by default. */
export function callerRef(a) {
  if (a.ref) return { ref: a.ref, comment: '' };
  if (a.releaseSha) return { ref: a.releaseSha, comment: ` # ${TAG}` };
  return { ref: TAG, comment: '' };
}

export function renderCaller(a) {
  const withLines = [];
  if (a.cloud === 'aws') {
    withLines.push(`aws-role-arn: ${a.awsRoleArn || '${{ vars.DAWNFIX_AWS_ROLE_ARN }}'}`);
    withLines.push(`aws-region: ${a.awsRegion} # STS region; keep it equal to region: in .dawnfix.yml`);
  } else withLines.push(`gcp-wif-provider: ${a.gcpWifProvider || '${{ vars.DAWNFIX_GCP_WIF_PROVIDER }}'}`);
  if (a.installCommand) withLines.push(`install-command: ${q(a.installCommand)}`);
  if (a.nodeVersion) withLines.push(`node-version: ${q(a.nodeVersion)} # the fix job's Node`);
  if (a.publicRepo) withLines.push('upload-findings: "false" # public repo: the findings artifact would be public');
  const { ref, comment } = callerRef(a);
  return [
    `# Dawnfix (${REPO_URL}), written by \`npx dawnfix init\`. The jobs are in the`,
    "# reusable workflow below. Keep all four permissions, even for diagnose: GitHub checks every job's against them.",
    'name: Dawnfix',
    'on:',
    `  schedule: [{ cron: ${q(a.schedule)} }] # the \`schedule\` of .dawnfix.yml`,
    '  workflow_dispatch: { inputs: { baseline: { type: boolean }, dry_run: { type: boolean } } }',
    ...(a.enterprise ? ['  pull_request: { types: [closed] } # hosted PR tracking (Enterprise)'] : []),
    'permissions: { contents: write, pull-requests: write, issues: write, id-token: write }',
    'jobs:',
    '  dawnfix:',
    `    uses: dawnfix/dawnfix/.github/workflows/dawnfix.yml@${ref}${comment}`,
    '    with:',
    ...withLines.map((l) => `      ${l}`),
    '    secrets:',
    '      DAWNFIX_AI_API_KEY: ${{ secrets.DAWNFIX_AI_API_KEY }} # your AI API key (Claude today)',
    '      DAWNFIX_ENTERPRISE_KEY: ${{ secrets.DAWNFIX_ENTERPRISE_KEY }} # optional',
    '',
  ].join('\n');
}

export function nextSteps(a, repo) {
  const [org, name] = (repo.slug || 'OWNER/REPO').split('/');
  const out = ['Next steps. You run these; dawnfix never asks for or stores a secret.', ''];
  let n = 1;
  if (a.cloud === 'aws') {
    const subject = (a.subjectPrefix ? ` \\\n       SubjectPrefix=${a.subjectPrefix}` : '') + (a.bindWorkflow ? ' BindWorkflow=true' : '');
    const provider = providerOverrides(a, { what: "GitHub's OIDC provider", readme: `${REPO_URL}/blob/${TAG}/infra/aws/README.md` });
    out.push(`${n++}. The read-only AWS role (CloudFormation; logs and alarms read only, trusts only ${org}/${name} on ${repo.branch}):`,
      `   ${REPO_URL}/blob/${TAG}/infra/aws/dawnfix-read-role.yaml`,
      `   curl -fsSLO ${RAW}/infra/aws/dawnfix-read-role.yaml`,
      '   aws cloudformation deploy --template-file dawnfix-read-role.yaml \\',
      `     --stack-name dawnfix-read-${name} --capabilities CAPABILITY_NAMED_IAM --region ${a.awsRegion} \\`,
      `     --parameter-overrides GitHubOrg=${org} GitHubRepo=${name} Branch=${repo.branch} \\`,
      `       ${provider.args} RoleName=${roleNameOf(a, `dawnfix-read-${name}`)} ${scopeOverrides(a)}${subject}`,
      ...provider.notes);
    if (a.subjectKind === 'immutable') {
      out.push(`   This repo uses GitHub's immutable OIDC subject (${a.subjectPrefix}:...), so the trust needs SubjectPrefix.`);
    } else if (!a.subjectPrefix) {
      out.push(`   (If gh api repos/${org}/${name}/actions/oidc/customization/sub shows "use_immutable_subject": true,`,
        '   add SubjectPrefix=<its sub_claim_prefix>, or the role cannot be assumed.)');
    }
    out.push(...sharedAccountNote(a));
    if (!a.awsRoleArn) {
      out.push(`   gh variable set DAWNFIX_AWS_ROLE_ARN --body "$(aws cloudformation describe-stacks --stack-name dawnfix-read-${name} \\`,
        `     --region ${a.awsRegion} --query \"Stacks[0].Outputs[?OutputKey=='RoleArn'].OutputValue\" --output text)"`,
        '   and put the same ARN in role: of .dawnfix.yml.');
    }
  } else {
    out.push(`${n++}. Workload Identity Federation (roles/logging.viewer only, trusts only ${org}/${name} on ${repo.branch}):`,
      `   ${REPO_URL}/blob/${TAG}/infra/gcp/setup-wif.sh`,
      `   curl -fsSLO ${RAW}/infra/gcp/setup-wif.sh`,
      `   bash setup-wif.sh --branch ${repo.branch} ${a.gcpProject} ${org}/${name}`,
      `   (It keys the trust on the repository's immutable ids, from gh api repos/${org}/${name} --jq '.id, .owner.id';`,
      '   without gh, add --repo-id <id> --owner-id <owner id>.)');
    if (!a.gcpWifProvider) out.push('   gh variable set DAWNFIX_GCP_WIF_PROVIDER --body "<the provider name setup-wif.sh prints>"');
  }
  out.push(`${n++}. Secrets (gh asks for the value and does not echo it):`,
    '   gh secret set DAWNFIX_AI_API_KEY       # your AI API key (Claude today)',
    '   gh secret set DAWNFIX_ENTERPRISE_KEY   # optional, Enterprise only: turns on hosted reporting',
    `${n++}. Try it locally first. The role trusts only GitHub Actions, so this dry run uses YOUR OWN`,
    `   ${a.cloud === 'aws' ? 'AWS credentials (AWS_PROFILE)' : 'Google credentials (gcloud auth application-default login)'}; it writes and sends nothing:`,
    `   python3 -m venv ~/.cache/dawnfix/venv && ~/.cache/dawnfix/venv/bin/pip install --no-cache-dir "dawnfix${a.cloud === 'gcp' ? '[gcp]' : ''}==${VERSION}"`,
    '   A release can take a few minutes to reach pip\'s index: on "No matching distribution", retry up to 5 times, 30 s apart:',
    `   for i in 1 2 3 4 5; do ~/.cache/dawnfix/venv/bin/pip install --no-cache-dir "dawnfix${a.cloud === 'gcp' ? '[gcp]' : ''}==${VERSION}" && break; sleep 30; done`,
    ...(a.cloud === 'aws' ? [
      ...verifyLines(a, { raw: RAW })] : []),
    '   ~/.cache/dawnfix/venv/bin/dawnfix tick --config .dawnfix.yml --state "$(mktemp -d)/state.json" --baseline --dry-run',
    `${n++}. Commit both files on a branch, open a pull request and merge it.`,
    `${n++}. gh workflow run dawnfix.yml -f dry_run=true   # in CI, with the read-only ${a.cloud === 'aws' ? 'role' : 'identity'}: prints exactly what would leave your account`,
    '   gh workflow run dawnfix.yml -f baseline=true  # records what is already failing, opens nothing',
    `${n++}. npx dawnfix doctor`);
  return out.join('\n') + '\n';
}

function fail(io, msg) {
  io.stderr(`dawnfix init: ${msg}\n`);
  return 2;
}

export async function init(argv, io) {
  let v;
  try {
    ({ values: v } = parseArgs({ args: argv, options: OPTIONS, allowPositionals: false, strict: true }));
  } catch (e) {
    return fail(io, `${e.message}\n\n${INIT_HELP}`);
  }
  if (v.help) {
    io.stdout(INIT_HELP);
    return 0;
  }
  const repo = detectRepo(v.dir || io.cwd);
  if (!repo) return fail(io, 'not inside a git repository: run it at the root of the repo Dawnfix should watch');
  if (v.host && v.platform && v.host !== v.platform) return fail(io, `--host ${q(v.host)} and --platform ${q(v.platform)} differ; give one`);
  const host = v.host || v.platform || (repo.gitlab ? 'gitlab' : repo.bitbucket ? 'bitbucket' : 'github');
  if (!['github', 'gitlab', 'bitbucket'].includes(host)) return fail(io, `--host must be github, gitlab or bitbucket, not ${q(host)}`);
  const envName = /^[A-Za-z0-9_.-]{1,64}$/;
  for (const k of ['parity-left', 'parity-right']) if (v[k] !== undefined && !envName.test(v[k])) return fail(io, `--${k} must be an environment name of .parity.yml, not ${q(v[k])}`);
  const gitlab = host === 'gitlab';
  const bitbucket = host === 'bitbucket';
  if (gitlab && v.ref) return fail(io, `--ref is for GitHub; on GitLab the include is pinned to ${TAG} with its integrity hash`);
  if (gitlab && v.enterprise) return fail(io, '--enterprise (closed-PR events) is for GitHub; on GitLab the Enterprise key alone turns hosted reporting on');
  if (bitbucket && v.ref) return fail(io, `--ref is for GitHub; on Bitbucket the pipeline is the template of ${TAG}`);
  if (bitbucket && v.enterprise) return fail(io, '--enterprise (closed-PR events) is for GitHub; on Bitbucket the Enterprise key alone turns hosted reporting on');
  if (gitlab && !repo.gitlab) io.stderr('dawnfix init: no GitLab remote named origin; the next steps say GROUP/PROJECT\n');
  if (bitbucket && !repo.bitbucket) io.stderr('dawnfix init: no bitbucket.org remote named origin; the next steps say WORKSPACE/REPO\n');
  if (host === 'github' && !repo.slug) io.stderr('dawnfix init: no GitHub remote named origin; the next steps say OWNER/REPO\n');

  const ask = io.isTTY && !v.yes ? createInterface({ input: io.stdin, output: io.stdoutStream }) : null;
  const prompt = async (text, dflt) => {
    if (!ask) return dflt;
    const answer = (await ask.question(`${text}${dflt ? ` [${dflt}]` : ''}: `)).trim();
    return answer || dflt;
  };
  try {
    const tools = parseTools(v.tools ?? await prompt(`What to set up (${TOOLS.join(', ')}; comma separated)`, 'dawnfix'));
    if (!tools) return fail(io, `--tools takes a comma list of ${TOOLS.join(', ')}, not ${q(v.tools)}`);
    if (tools.includes('receipt') && host !== 'github') return fail(io, RECEIPT_SOON);
    const main = tools.includes('dawnfix');
    const extra = tools.filter((t) => t !== 'dawnfix');
    const guess = detectCommands(repo.root);
    const a = { host, ref: v.ref || '', enterprise: Boolean(v.enterprise), schedule: v.schedule || '17 * * * *' };
    a.parityLeft = v['parity-left'] || 'dev';
    a.parityRight = v['parity-right'] || 'prod';
    if (a.parityLeft === a.parityRight) return fail(io, '--parity-left and --parity-right must differ');
    if (!tools.includes('parity') && (v['parity-left'] || v['parity-right'])) return fail(io, '--parity-left and --parity-right are for --tools parity');
    if (main) {
      a.phiMode = Boolean(v['phi-mode']);
      a.fixPrsPerDay = v['fix-prs-per-day'] === undefined ? 3 : Number(v['fix-prs-per-day']);
      if (!Number.isInteger(a.fixPrsPerDay) || a.fixPrsPerDay < 1) return fail(io, `--fix-prs-per-day must be a whole number of 1 or more, not ${q(v['fix-prs-per-day'])}`);
      a.cloud = v.cloud || (v['gcp-project'] ? 'gcp' : await prompt('Where are the logs: aws or gcp', 'aws'));
      if (!['aws', 'gcp'].includes(a.cloud)) return fail(io, `--cloud must be aws or gcp, not ${q(a.cloud)}`);
      a.logGroups = [];
      if (a.cloud === 'aws') {
        a.awsRegion = v['aws-region'] || (await prompt('AWS region of the log groups', 'us-east-1'));
        a.logGroups = v['log-group'] || (await prompt('CloudWatch log groups to watch, comma separated (blank: alarms only)', ''))
          .split(',').map((s) => s.trim()).filter(Boolean);
        a.alb = v.alb || '';
        a.alarmPrefix = v['alarm-prefix'] || '';
        a.alarms = v['no-alarms'] ? false : v.alarms ?? (a.alarmPrefix || (a.logGroups.length === 0 && !a.alb) ? true
          : (await prompt('Also report alarms in ALARM (y/n)', 'n')).startsWith('y'));
        if (a.alarms && !a.alarmPrefix && !v['alarm-prefix']) {
          a.alarmPrefix = await prompt('Only alarms whose name starts with (blank: every alarm in the account)', '');
        }
        if (v['no-alarms'] && v['alarm-prefix']) return fail(io, '--alarm-prefix and --no-alarms contradict each other');
        if (a.alarms && !a.alarmPrefix) {
          io.stderr('dawnfix init: alarms on without --alarm-prefix reads every alarm in ALARM in the AWS account; '
            + 'in an account shared with other environments use --alarm-prefix or --no-alarms\n');
        }
        a.awsRoleArn = v['aws-role-arn'] || (await prompt('Read-only role ARN, if it exists (blank: set it up next)', ''));
        // Does the account already hold this host's OIDC provider? (read-only, the user's own credentials)
        a.oidcProvider = oidcProvider(gitlab ? GITLAB_ISSUER : bitbucket ? bitbucketIssuer(repo.bitbucket?.workspace || 'WORKSPACE') : GITHUB_ISSUER,
          { env: io.env, cwd: repo.root });
        if (host === 'github') {
          a.subjectPrefix = v['subject-prefix'] || '';
          if (a.subjectPrefix && !SUBJECT_PREFIX.test(a.subjectPrefix)) {
            return fail(io, `--subject-prefix must be repo:OWNER@OWNER_ID/REPO@REPO_ID (the sub_claim_prefix GitHub reports), not ${q(a.subjectPrefix)}`);
          }
          if (!a.subjectPrefix) {
            const s = oidcSubject(repo.slug, { cwd: repo.root, env: io.env });
            a.subjectKind = s.kind;
            if (s.kind === 'immutable') a.subjectPrefix = s.prefix;
            if (s.kind === 'custom' && [...s.keys].sort().join(',') === 'context,job_workflow_ref,repo') {
              // The subject names the calling workflow: the role can trust the Dawnfix workflow only.
              a.bindWorkflow = true;
              io.stderr(`dawnfix init: ${repo.slug}'s OIDC subject includes job_workflow_ref, so the role trusts the Dawnfix workflow only (BindWorkflow=true)\n`);
            } else if (s.kind === 'custom') {
              io.stderr(`dawnfix init: ${repo.slug} customizes its OIDC subject (claims ${s.keys.join(', ')}); the role template trusts `
                + 'repo:OWNER/REPO:... or the immutable repo:OWNER@ID/REPO@ID:... form only, so write the trust condition by hand\n');
            }
          } else a.subjectKind = 'immutable';
        }
      } else if (v['alarm-prefix'] || v.alb || v['subject-prefix']) {
        return fail(io, '--alarm-prefix, --alb and --subject-prefix are for AWS');
      } else {
        a.gcpProject = v['gcp-project'] || (await prompt('GCP project id', ''));
        if (!a.gcpProject) return fail(io, '--gcp-project is required with --cloud gcp');
        a.gcpWifProvider = v['gcp-wif-provider'] || (await prompt('Workload identity provider, if it exists (blank: set it up next)', ''));
      }
      a.autonomy = v.autonomy || (bitbucket && !v['self-hosted-runner'] ? 'diagnose'
        : await prompt('Autonomy: diagnose (issues only), plan or draft-pr', 'diagnose'));
      if (!['diagnose', 'plan', 'draft-pr'].includes(a.autonomy)) return fail(io, `--autonomy must be diagnose, plan or draft-pr, not ${q(a.autonomy)}`);
      if (bitbucket && a.autonomy !== 'diagnose' && !v['self-hosted-runner']) return fail(io, BB_FIX_REFUSED);
      if (bitbucket && a.autonomy === 'diagnose') io.stderr(`dawnfix init: ${BB_DIAGNOSE_ONLY}\n`);
      const fixes = a.autonomy !== 'diagnose';
      a.testCommand = v['test-command'] ?? (fixes ? await prompt('Test command the fix agent may run', guess.test) : guess.test);
      a.installCommand = v['install-command'] ?? (fixes ? await prompt('Install command before the fix agent runs', guess.install) : '');
      a.nodeVersion = v['node-version'] || '';
      if (a.nodeVersion && !/^[A-Za-z0-9.*^~=<>| /-]{1,40}$/.test(a.nodeVersion)) {
        return fail(io, `--node-version must be a Node version such as 22, 22.11.0 or lts/*, not ${q(a.nodeVersion)}`);
      }
      if (a.nodeVersion && host !== 'github') return fail(io, '--node-version is for GitHub (the reusable workflow\'s node-version input)');
      if (a.autonomy === 'draft-pr' && !a.testCommand) {
        io.stderr('dawnfix init: draft-pr without a test command can only open issues (no failing test, no PR)\n');
      }
      if (a.awsRoleArn && !/^arn:aws[a-z-]*:iam::\d{1,12}:role\/[\w+=,.@/-]+$/.test(a.awsRoleArn)) {
        return fail(io, `--aws-role-arn ${q(a.awsRoleArn)} is not an IAM role ARN`);
    }
    if (a.ref && !/^(v\d+(\.\d+){0,2}|[0-9a-f]{40})$/.test(a.ref)) return fail(io, `--ref must be a release tag (${TAG}, ${MAJOR_REF}) or a commit SHA, not ${q(a.ref)}`);
    if (a.ref && /^v\d+(\.\d+)?$/.test(a.ref)) {
      io.stderr(`dawnfix init: --ref ${a.ref} is a moving tag: every new release reaches this workflow (which gets id-token and your AI key) without a change in your repo\n`);
    }
    }
    if (a.ref && !/^(v\d+(\.\d+){0,2}|[0-9a-f]{40})$/.test(a.ref)) return fail(io, `--ref must be a release tag (${TAG}, ${MAJOR_REF}) or a commit SHA, not ${q(a.ref)}`);
    if (host === 'github' && !a.ref) a.releaseSha = releaseSha(io.env);
    if (host === 'github') {
      const vis = repoVisibility(repo.slug, { cwd: repo.root, env: io.env });
      a.publicRepo = vis === 'public';
      if (a.publicRepo) io.stderr(`dawnfix init: WARNING ${repo.slug} ${PUBLIC_REPO_WARNING}\n`);
    }
    // Parity on GitLab or Bitbucket: does the account hold that CI's OIDC provider already?
    if (tools.includes('parity') && host !== 'github') {
      a.parityProvider = main && a.cloud === 'aws' ? a.oidcProvider
        : oidcProvider(gitlab ? GITLAB_ISSUER : bitbucketIssuer(repo.bitbucket?.workspace || 'WORKSPACE'), { env: io.env, cwd: repo.root });
    }

    let files = [];
    if (main) {
      const config = renderConfig(a);
      const errors = validate(CONFIG_SCHEMA, parseYaml(config));
      if (errors.length) return fail(io, `these settings make an invalid .dawnfix.yml:\n${errors.map((e) => `  ${e.path}: ${e.message}`).join('\n')}`);
      files.push(['.dawnfix.yml', config]);
    }
    if (gitlab) {
      files.push(['.gitlab-ci.yml', main
        ? renderGitlabCi(a).replace(includeSnippet(), `${extra.map((t) => `# Also Dawnfix ${t[0].toUpperCase()}${t.slice(1)}: its jobs run when DAWNFIX_${t.toUpperCase()} is true.\n`).join('')}${gitlabIncludes(tools)}`)
        : renderGitlabToolsCi(tools)]);
    } else if (bitbucket) {
      files.push([BB_FILE, main && !extra.length ? BB_TEMPLATE : combineBitbucket(tools)]);
    } else {
      if (main) files.push(['.github/workflows/dawnfix.yml', renderCaller(a)]);
      for (const t of extra) files.push([githubToolFile(t), renderGithubToolCaller(t, a, repo, callerRef(a))]);
    }
    let exists;
    try {
      exists = files.filter(([p]) => checkTarget(repo.root, p).exists).map(([p]) => p);
    } catch (e) {
      if (e instanceof UnsafePath) return fail(io, e.message);
      throw e;
    }
    // An existing .gitlab-ci.yml is the user's pipeline: never touched, not even with --force.
    const keepCi = gitlab && exists.includes('.gitlab-ci.yml');
    let ciNote = '';
    if (keepCi) {
      files = files.filter(([p]) => p !== '.gitlab-ci.yml');
      exists = exists.filter((p) => p !== '.gitlab-ci.yml');
      const current = readFileSync(join(repo.root, '.gitlab-ci.yml'), 'utf8');
      if (extra.length) {
        const missing = tools.filter((t) => !gitlabHas(current, t));
        ciNote = missing.length
          ? '.gitlab-ci.yml exists, so dawnfix does not change it (not even with --force). Paste these lines\n'
            + 'into it (with a top-level include: already there, add the list items under it):\n\n'
            + `${gitlabIncludes(missing)}\n`
            + (tools.length > missing.length ? `Already there: ${tools.filter((t) => !missing.includes(t)).join(', ')} (left as it is).\n` : '')
          : `.gitlab-ci.yml exists and already includes ${tools.join(', ')}; it is left as it is.\n`
            + `To move them to ${TAG}, replace those includes with these lines:\n\n${gitlabIncludes(tools)}\n`;
      } else ciNote = hasDawnfix(current)
        ? '.gitlab-ci.yml exists and already includes the Dawnfix template (or defines its jobs); it is left as it is.\n'
          + `To move it to ${TAG}, replace that include with these lines:\n\n${includeSnippet()}\n`
        : '.gitlab-ci.yml exists, so dawnfix does not change it (not even with --force). Paste these lines\n'
          + 'into it (with a top-level include: already there, add the list item under it):\n\n'
          + `${includeSnippet()}\n`
          + 'Then set the CI/CD variables below. The jobs run only in pipelines with DAWNFIX_RUN=true.\n';
    }
    // An existing bitbucket-pipelines.yml likewise: never touched; the part to merge is printed.
    const keepBb = bitbucket && exists.includes(BB_FILE);
    if (keepBb) {
      files = files.filter(([p]) => p !== BB_FILE);
      exists = exists.filter((p) => p !== BB_FILE);
      const current = readFileSync(join(repo.root, BB_FILE), 'utf8');
      if (extra.length) {
        const missing = tools.filter((t) => (t === 'dawnfix' ? !bbHasDawnfix(current) : !bitbucketHas(current, t)));
        ciNote = `${BB_FILE} exists, so dawnfix does not change it (not even with --force).`
          + (missing.length ? ' Merge these lines into it:\n' : ` It already defines ${tools.join(', ')}.\n`)
          + missing.map((t) => (t === 'dawnfix'
            ? `\nDawnfix: the dawnfix-state cache and the four steps under your definitions: (caches: and steps:), and the\ncustom pipeline dawnfix under your pipelines: (custom:). Keep the YAML anchors.\n\n${bbSnippet()}`
            : `\nDawnfix ${t[0].toUpperCase()}${t.slice(1)}: under your pipelines: (custom:), indented as here:\n\n${bitbucketBlock(t)}`)).join('');
      } else ciNote = bbHasDawnfix(current)
        ? `${BB_FILE} exists and already defines the Dawnfix pipeline; it is left as it is.\n`
          + `To move it to ${TAG}, replace its Dawnfix steps and caches with these lines:\n\n${bbSnippet()}\n`
        : `${BB_FILE} exists, so dawnfix does not change it (not even with --force). Merge these lines into it:\n`
          + 'the dawnfix-state cache and the four steps under your definitions: (caches: and steps:), and the\n'
          + 'custom pipeline dawnfix under your pipelines: (custom:). Keep the YAML anchors.\n\n'
          + `${bbSnippet()}\n`
          + 'Then set the deployment environments and variables below. The pipeline runs only from its schedule or by hand.\n';
    }
    const mainSteps = () => (gitlab ? gitlabNextSteps(a, repo, { wroteCi: !keepCi })
      : bitbucket ? bitbucketNextSteps(a, repo, { wroteCi: !keepBb }) : nextSteps(a, repo));
    const steps = () => {
      let text = main ? mainSteps() : 'Next steps. You run these; dawnfix never asks for or stores a secret.\n';
      for (const t of extra) {
        const r = t === 'parity' ? parityNextSteps(host, a, repo, 1, io.env) : t === 'flare' ? flareNextSteps(host, a, repo, 1) : receiptNextSteps(a, repo, 1);
        text += `\nDawnfix ${t[0].toUpperCase()}${t.slice(1)}:\n${r.lines.join('\n')}\n`;
      }
      if (!main && host !== 'github') {
        const file = gitlab ? '.gitlab-ci.yml' : BB_FILE;
        text += `\nCommit ${file} on a branch, open a ${gitlab ? 'merge' : 'pull'} request and merge it.\n`;
      }
      return text;
    };
    const where = gitlab ? repo.gitlab?.path : bitbucket ? (repo.bitbucket && `${repo.bitbucket.workspace}/${repo.bitbucket.slug}`) : repo.slug;

    io.stdout(`Dawnfix ${VERSION} in ${where || repo.root}. ${v['dry-run'] ? 'Dry run: nothing is written.' : 'These files will be written:'}\n`);
    for (const [p, text] of files) {
      io.stdout(`\n--- ${p}${exists.includes(p) ? ' (exists; replaced only with --force)' : ''}\n${text}`);
    }
    io.stdout('---\n\n');
    if (ciNote) io.stdout(`${ciNote}\n`);
    if (v['dry-run']) {
      io.stdout(steps());
      return 0;
    }
    if (exists.length && !v.force) return fail(io, `${exists.join(' and ')} exist already; re-run with --force to replace, or run npx dawnfix doctor`);
    if (!v.yes) {
      if (!ask) return fail(io, 'not a terminal: re-run with --yes to write these files (or --dry-run to only show them)');
      const ok = (await ask.question('Write these files? [y/N]: ')).trim().toLowerCase();
      if (!ok.startsWith('y')) {
        io.stdout('Nothing written.\n');
        return 1;
      }
    }
    for (const [p, text] of files) {
      try {
        safeWrite(repo.root, p, text, { overwrite: Boolean(v.force) });
      } catch (e) {
        if (e instanceof UnsafePath) return fail(io, e.message);
        throw e;
      }
      io.stdout(`wrote ${p}\n`);
    }
    io.stdout(`\n${steps()}`);
    return 0;
  } finally {
    ask?.close();
  }
}
