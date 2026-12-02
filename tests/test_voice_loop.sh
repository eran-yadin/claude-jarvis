#!/bin/bash
# Live check of the voice client through a virtual PipeWire mic: no real mic,
# no sound in the room, no brain (echo mode). Needs pactl + paplay.
#
# Run: bash tests/test_voice_loop.sh
set -u
cd "$(dirname "$0")/.."
T=$(mktemp -d); LOG=$T/client.log; FAIL=0
M1=$(pactl load-module module-null-sink sink_name=jarvis_test_mic sink_properties=device.description=jarvis_test_mic)
M2=$(pactl load-module module-null-sink sink_name=jarvis_test_out sink_properties=device.description=jarvis_test_out)
stop_client() {   # Ctrl-C, wait up to 5 s, then force: never leave a client running
  [ -n "${PID:-}" ] || return 0
  kill -INT $PID 2>/dev/null
  for i in $(seq 50); do kill -0 $PID 2>/dev/null || return 0; sleep 0.1; done
  echo "client ignored Ctrl-C, killing it"; kill -KILL $PID 2>/dev/null; return 1
}
cleanup() { stop_client; pactl unload-module $M1; pactl unload-module $M2; rm -rf "$T"; }
trap cleanup EXIT
play() { PULSE_SINK=jarvis_test_mic paplay "$T/$1.wav"; }
count() { grep -a -c -- "$1" $LOG; }
check() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; FAIL=1; fi; }
ctl() { .venv/bin/python -m client.ctl "$1" >/dev/null; }
waitfor() { for i in $(seq $(( $3 * 10 ))); do [ $(count "$1") -ge $2 ] && return 0; sleep 0.1; done; return 1; }
state() { cat "$XDG_RUNTIME_DIR/jarvis-voice.state" 2>/dev/null; }
ACT=$T/state/jarvis/activations.jsonl   # the test's own activation log, not the real one

.venv/bin/python -m tests.make_test_audio "$T" en_US-ryan-high 2>/dev/null || .venv/bin/python -m tests.make_test_audio "$T"
XDG_STATE_HOME=$T/state PULSE_SOURCE=jarvis_test_mic.monitor PULSE_SINK=jarvis_test_out JARVIS_INPUT_DEVICE=pulse JARVIS_OUTPUT_DEVICE=pulse PYTHONUNBUFFERED=1 \
  .venv/bin/python -X faulthandler -m client.voice --echo > $LOG 2>&1 &
PID=$!
for i in $(seq 120); do grep -aq ready $LOG && break; sleep 0.5; done

play noise; sleep 2
check "no wake on speech without the wake word" '[ $(count "^\[recording\]") -eq 0 ]'

play time; sleep 4
check "wake word -> transcript" 'grep -aiq "you: what time is it" $LOG'

ctl mute; play time; sleep 2; ctl unmute; sleep 0.5
check "muted ignores the wake word" '[ $(count "you: ") -eq 1 ]'

L=$(count "^\[listening\]")
ctl ptt; play noise; sleep 3
check "push-to-talk records without the wake word" 'grep -aiq "you: the .* will be sunny" $LOG'
check "reply is spoken as it streams (first-audio time logged)" 'grep -aq "first audio [0-9]* ms" $LOG'

waitfor "^\[listening\]" $((L + 1)) 15
check "after a reply he keeps listening" '[ "$(state)" = listening ]'
L=$(count "^\[listening\]"); play followup; sleep 4
check "follow-up works without the wake word" 'grep -aiq "you: and what about tomorrow" $LOG'
check "...and is logged as a follow-up" 'grep -q "\"trigger\": \"followup\"" $ACT'

waitfor "^\[listening\]" $((L + 1)) 15
play thanks; sleep 3
check "\"thanks, that's all\" ends the conversation" 'grep -aq "(goodbye)" $LOG && ! grep -aiq "you: thanks" $LOG'
check "...and he waits for the wake word again" '[ "$(state)" = idle ]'
n=$(count "you: "); play followup; sleep 3
check "no follow-up once the conversation ended" '[ $(count "you: ") -eq $n ]'

L=$(count "^\[listening\]"); play time
waitfor "^\[listening\]" $((L + 1)) 15; sleep 7
check "the follow-up window closes by itself" '[ "$(state)" = idle ]'
n=$(count "you: "); play followup; sleep 3
check "...and speech after it is ignored" '[ $(count "you: ") -eq $n ]'

before=$(count "^\[speaking\]")
play long
for i in $(seq 60); do [ $(count "^\[speaking\]") -gt $before ] && break; sleep 0.1; done
sleep 0.5; play time; sleep 4
check "hey jarvis while speaking interrupts it" 'grep -q "\"trigger\": \"interrupt\"" $ACT'

sleep 8; play noisy; sleep 3
check "in background noise the recording ends when you stop, not at the 15 s limit" \
  'python3 -c "import json,sys; e=[json.loads(l) for l in open(\"$ACT\")][-1]; sys.exit(not (\"going on\" in e[\"transcript\"].lower() and e[\"audio_s\"] < 5))"'

RUNNING=$(pgrep -f "^\S*python\S* .*-m client\.voice" | grep -vx "$PID" | wc -l)
check "no other voice client was running" '[ $RUNNING -eq 0 ]'
stop_client; STOPPED=$?; PID=
check "client quits cleanly on Ctrl-C" '[ $STOPPED -eq 0 ] && ! pgrep -f "^\S*python\S* .*-m client\.voice" >/dev/null'
check "control socket removed on exit" '[ ! -e "$XDG_RUNTIME_DIR/jarvis-voice.sock" ]'
check "no audio errors or crashes" '[ $(grep -acE "pa_linux_alsa|Traceback|Fatal Python error" $LOG) -eq 0 ]'
[ $FAIL -eq 0 ] && echo "ALL OK" || { echo "--- client log"; cat $LOG; }
exit $FAIL
