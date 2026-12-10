"""Use a graceful Nginx generation boundary while the old Dynamo routes drain."""
import shlex

from live_observe import command

from runtime import ADDR, CFG

CONFIG = CFG["nginx_config"]
SERVICE = CFG["nginx_service"]
LOCK = "/run/lock/kseo-k31-coding-nginx.lock"
SOURCE_LINE = f"            proxy_pass http://{ADDR[3]}:29688;\n"
FRONT_HEADER = "x-dynamo-prefill-instance-id"
DECODE_HEADER = "x-dynamo-worker-instance-id"


def render(original, prefill, decode, percent=100):
    if (original.count(SOURCE_LINE) != 1 or FRONT_HEADER in original or DECODE_HEADER in original
            or "worker_shutdown_timeout" in original):
        raise RuntimeError("Nginx differs from the audited production routing structure")
    if not all(type(i) is int and 0 < i < 2**64 for i in (prefill, decode)) or prefill == decode:
        raise ValueError("Routing IDs are missing or invalid")
    if percent == 100:
        p, d = prefill, decode
    else:
        if not 0 < percent < 100 or original.count("http {\n") != 1 or "kseo_pair_bucket" in original:
            raise RuntimeError("Cannot install a partial cutover in this Nginx configuration")
        fragment = (
            f'    split_clients "$request_id" $kseo_pair_bucket {{ {percent}% keep; * normal; }}\n'
            f'    map $kseo_pair_bucket $kseo_keep_p {{ keep {prefill}; default ""; }}\n'
            f'    map $kseo_pair_bucket $kseo_keep_d {{ keep {decode}; default ""; }}\n'
        )
        original = original.replace("http {\n", "http {\n" + fragment, 1)
        p, d = "$kseo_keep_p", "$kseo_keep_d"
    begin = f"            proxy_set_header {FRONT_HEADER} {p};\n"
    end = f"            proxy_set_header {DECODE_HEADER} {d};\n"
    return original.replace(SOURCE_LINE, begin + end + SOURCE_LINE, 1)


def worker_generations(run):
    result = command(run, 5, f"""
master="$(systemctl show {SERVICE} -p MainPID --value)"
test "$master" -gt 1
ps --ppid "$master" -o pid=,args= | while read -r child args; do
    case "$args" in *"nginx: worker process"*)
       test -r "/proc/$child/stat" && printf '%s:%s\n' "$child" "$(awk '{{print $22}}' "/proc/$child/stat")" || :
       ;;
    esac
done
""")
    return set(result.splitlines())


def install(run, candidate_path, expected_path, apply=False):
    candidate = shlex.quote(str(candidate_path))
    expected = shlex.quote(str(expected_path))
    script = f"""
exec 9>{LOCK}
flock -n 9
systemctl is-active --quiet {SERVICE}
cmp -s -- {expected} {CONFIG}
/usr/sbin/nginx -T -c {candidate} > {candidate}.expanded 2> {candidate}.syntax
if grep -Eq '^[[:space:]]*worker_shutdown_timeout[[:space:]]' {candidate}.expanded; then
    exit 22
fi
"""
    if apply:
        script += f"""
install -m "$(stat -c %a {CONFIG})" -- {candidate} {CONFIG}.kseo1p1d
mv -f -- {CONFIG}.kseo1p1d {CONFIG}
date +%s.%N
systemctl reload {SERVICE}
date +%s.%N
cmp -s -- {candidate} {CONFIG}
systemctl is-active --quiet {SERVICE}
"""
    return command(run, 5, script)
