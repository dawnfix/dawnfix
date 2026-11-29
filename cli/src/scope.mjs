// The role's scope parameters from what init was told, for every host's next steps: the
// smallest set of log group patterns (LogGroupPrefix, LogGroupPrefix2-4) that covers the log
// groups without reaching past them, and AlarmNamePrefix when alarms are limited by a prefix.
// And the lines that say what stays account-wide.

const LOG_GROUP_PREFIX = /^[A-Za-z0-9_./#-]*\*$/; // the template's AllowedPattern
const ALARM_NAME_PREFIX = /^[A-Za-z0-9_./#:+=@-]{1,200}$/; // likewise
/** The template's log group pattern parameters, in order. */
export const PREFIX_PARAMS = ['LogGroupPrefix', 'LogGroupPrefix2', 'LogGroupPrefix3', 'LogGroupPrefix4'];

function commonPrefix(names) {
  if (!names.length) return '';
  let p = names[0];
  for (const n of names.slice(1)) while (!n.startsWith(p)) p = p.slice(0, -1);
  return p;
}

/** Drops each pattern another one already covers; keeps the configured order (log_groups: in .dawnfix.yml). */
function dedupe(stems) {
  const unique = [...new Set(stems)];
  return unique.filter((s) => !unique.some((o) => o !== s && s.startsWith(o)));
}

/**
 * The log group patterns for the role, at most PREFIX_PARAMS.length of them. Each log group
 * is its own pattern (NAME*: the group and its streams), so /ecs/staging/api and
 * /aws/lambda/staging-billing stay two patterns instead of widening to "/*" (which, in an account
 * shared with production, reads production too). Only past four patterns are the closest two
 * merged into their common prefix; `merges` lists each pattern that replaced two or more of the
 * given log groups ({ pattern, from: [log groups] }), and `merged` is true only when there is one.
 * A log group another given pattern already covers is dropped, which is not a merge. The patterns
 * keep the order of the configured log groups (LogGroupPrefix is the first). No log groups, or a
 * name the template cannot take: ["*"].
 */
export function logGroupPatterns(logGroups = []) {
  const stems = logGroups.map((g) => String(g).replace(/\*$/, ''));
  if (!stems.length || stems.some((s) => !LOG_GROUP_PREFIX.test(`${s}*`))) return { patterns: ['*'], merged: false, merges: [] };
  const given = dedupe(stems);
  let set = given;
  while (set.length > PREFIX_PARAMS.length) {
    let best = null;
    for (let i = 0; i < set.length; i++) {
      for (let j = i + 1; j < set.length; j++) {
        const c = commonPrefix([set[i], set[j]]);
        if (!best || c.length > best.c.length) best = { i, j, c };
      }
    }
    // The merged pattern takes the place of the first of the two, so the order stays the configured one.
    set = dedupe(set.flatMap((s, k) => (k === best.i ? [best.c] : k === best.j ? [] : [s])));
  }
  // A pattern that is not one of the given ones replaced every given one it covers.
  const merges = set.filter((s) => !given.includes(s))
    .map((s) => ({ pattern: `${s}*`, from: given.filter((g) => g.startsWith(s)).map((g) => logGroups[stems.indexOf(g)]) }))
    .filter((m) => m.from.length > 1);
  const patterns = set.map((s) => `${s}*`);
  return { patterns: patterns.includes('*') ? ['*'] : patterns, merged: merges.length > 0, merges };
}

/** The LogGroupPrefix value alone (the first pattern); kept for callers of 0.5.1. */
export function logGroupPrefix(logGroups = []) {
  return logGroupPatterns(logGroups).patterns[0];
}

/** The role's AlarmNamePrefix when alarms are on and limited by a prefix the template takes, else ''. */
function alarmNamePrefix(a) {
  return a.alarms && a.alarmPrefix && ALARM_NAME_PREFIX.test(a.alarmPrefix) ? a.alarmPrefix : '';
}

/**
 * ` LogGroupPrefix='..'[ LogGroupPrefix2='..' ...][ AlarmNamePrefix='..' | ReadAlarms=false]` for
 * aws cloudformation deploy. Alarms off: ReadAlarms=false, so the role cannot list any alarm.
 */
export function scopeOverrides(a) {
  const { patterns } = logGroupPatterns(a.logGroups);
  let s = patterns.map((p, i) => `${PREFIX_PARAMS[i]}='${p}'`).join(' ');
  if (!a.alarms) s += ' ReadAlarms=false';
  else if (alarmNamePrefix(a)) s += ` AlarmNamePrefix='${alarmNamePrefix(a)}'`;
  return s;
}

/**
 * verify_readonly.py's arguments for this role: the log groups it must read, and the alarm
 * scope it was deployed with (--alarm-prefix for AlarmNamePrefix, --no-alarms for ReadAlarms=false).
 */
export function verifyArgs(a) {
  const args = [`--region ${a.awsRegion}`, ...(a.logGroups || []).map((g) => `--log-group '${g}'`)];
  if (!a.alarms) args.push('--no-alarms');
  else if (alarmNamePrefix(a)) args.push(`--alarm-prefix '${alarmNamePrefix(a)}'`);
  return args.join(' ');
}

/**
 * The verify_readonly.py lines of every host's next steps: the check that the role is read-only
 * and has the scope printed above (ReadAlarms=false: --no-alarms; AlarmNamePrefix: --alarm-prefix).
 * `venv`: also make ~/.cache/dawnfix/venv with boto3 (the GitHub steps have installed dawnfix there already).
 */
export function verifyLines(a, { raw, venv = false }) {
  return ['   Check the role is read-only and scoped as above (your own credentials, with iam:SimulatePrincipalPolicy):',
    ...(venv ? ['   python3 -m venv ~/.cache/dawnfix/venv && ~/.cache/dawnfix/venv/bin/pip install --no-cache-dir boto3'] : []),
    `   curl -fsSLO ${raw}/infra/aws/verify_readonly.py`,
    `   ~/.cache/dawnfix/venv/bin/python verify_readonly.py ${a.awsRoleArn || '<RoleArn>'} ${verifyArgs(a)}`,
    '   Exit 0: go on. Anything else: do not use the role.'];
}

/** What the role can read: its log group patterns, and what stays account-wide (shared accounts). */
export function sharedAccountNote(a) {
  const { patterns, merged, merges } = logGroupPatterns(a.logGroups);
  const out = [`   Log groups the role may read: ${patterns.join(', ')}${patterns[0] === '*' ? ' (every log group in the account)' : ''}.`];
  if (merged) {
    out.push(`   ${a.logGroups.length} log groups, and the role takes at most ${PREFIX_PARAMS.length} patterns, so some were merged:`);
    for (const m of merges) out.push(`     ${m.from.join(', ')} -> ${m.pattern}`);
    out.push('   Check that no merged pattern reaches another environment\'s log groups (verify_readonly.py --outside-log-group),',
      '   or give a wider pattern yourself (--log-group \'/ecs/staging/*\' covers every /ecs/staging/ group).');
  }
  out.push('   Shared account (other environments, e.g. production, in the same AWS account)? The role reads');
  out.push(`   log groups matching those patterns only${a.alarms ? (a.alarmPrefix ? ', alarms named ' + a.alarmPrefix + '* only' : ', but EVERY alarm in the account (--alarm-prefix or --no-alarms)') : ', and no alarm at all (ReadAlarms=false)'}.`);
  out.push('   Load balancer and metric reads (alb) cannot be scoped in IAM: they are account-wide.');
  return out;
}
