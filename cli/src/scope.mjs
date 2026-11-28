// The role's scope parameters from what init was told, for every host's next steps: the
// narrowest LogGroupPrefix that still covers the log groups, and AlarmNamePrefix when alarms
// are limited by a prefix. And the lines that say what stays account-wide.

const LOG_GROUP_PREFIX = /^[A-Za-z0-9_./#-]*\*$/; // the template's AllowedPattern
const ALARM_NAME_PREFIX = /^[A-Za-z0-9_./#:+=@-]{1,200}$/; // likewise

function commonPrefix(names) {
  if (!names.length) return '';
  let p = names[0];
  for (const n of names.slice(1)) while (!n.startsWith(p)) p = p.slice(0, -1);
  return p;
}

/** The LogGroupPrefix value: the log groups' common prefix and *, or * when they have none. */
export function logGroupPrefix(logGroups = []) {
  const p = `${commonPrefix(logGroups)}*`;
  return LOG_GROUP_PREFIX.test(p) ? p : '*';
}

/** ` LogGroupPrefix='..'[ AlarmNamePrefix='..']` for aws cloudformation deploy. */
export function scopeOverrides(a) {
  let s = `LogGroupPrefix='${logGroupPrefix(a.logGroups)}'`;
  if (a.alarms && a.alarmPrefix && ALARM_NAME_PREFIX.test(a.alarmPrefix)) s += ` AlarmNamePrefix='${a.alarmPrefix}'`;
  return s;
}

/** What the role can read beyond the log groups: for accounts shared with other environments. */
export function sharedAccountNote(a) {
  const out = ['   Shared account (other environments, e.g. production, in the same AWS account)? The role reads'];
  out.push(`   log groups matching LogGroupPrefix only${a.alarms ? (a.alarmPrefix ? ', alarms named ' + a.alarmPrefix + '* only' : ', but EVERY alarm in the account (--alarm-prefix or --no-alarms)') : ''}.`);
  out.push('   Load balancer and metric reads (alb) cannot be scoped in IAM: they are account-wide.');
  return out;
}
