#!/usr/bin/env python3
"""Windows-native runner for the samples2djidroneid Octave pipeline.

Upstream (anarkiwi/samples2djidroneid) wraps everything in a Linux Docker image:
Octave + patched proto17/dji_droneid scripts + native `remove_turbo` helper.
This runner does the same on Windows without Docker:

  1. calls octave-cli.exe on the patched process_file.m (see ..\\dji_droneid)
  2. collects FRAME: lines from Octave stdout
  3. decodes them with the upstream decode_djidroneid.py

Requirements:
  * GNU Octave for Windows (octave-cli.exe in PATH or --octave-cli / OCTAVE_CLI)
  * dji_droneid checkout patched with process_file.patch and remove_turbo.exe built
    (default location: ..\\dji_droneid)
  * input: interleaved complex float32 (cf32) I/Q at 15.36 or 30.72 MSPS
"""

import argparse
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
DECODE_DJIDRONEID = os.path.join(HERE, "decode_djidroneid.py")
DEFAULT_PROCESS_FILE = os.path.normpath(
    os.path.join(HERE, "..", "dji_droneid", "matlab", "updated_scripts", "process_file.m")
)

SAMPLE_RATES = (15.36e6, 30.72e6)

# Portable Octave zip extracted next to the repo (see WINDOWS_PORT.md)
_REPO_OCTAVE = os.path.normpath(
    os.path.join(HERE, "..", "tools", "octave-11.3.0-w64", "octave-11.3.0-w64", "mingw64", "bin", "octave-cli.exe")
)


def find_default_octave_cli():
    env = os.environ.get("OCTAVE_CLI")
    if env:
        return env
    if os.path.isfile(_REPO_OCTAVE):
        return _REPO_OCTAVE
    return "octave-cli"


def argument_parser():
    parser = argparse.ArgumentParser(
        description="Decode DJI DroneID frames from a cf32 I/Q recording (Windows-native)."
    )
    parser.add_argument(
        "--samp-rate",
        help="sample rate of recording in samples/sec (default: 15.36e6)",
        default=15.36e6,
        type=float,
        choices=list(SAMPLE_RATES),
    )
    parser.add_argument(
        "--center-offset",
        help="frequency shift applied to the recording before decoding, in Hz "
             "(samples are multiplied by exp(+j*2*pi*offset*n/fs)). Pass +f if the DroneID "
             "signal sits f Hz BELOW the tuning centre, or -f if it sits f Hz ABOVE it. "
             "Example: signal at +3 MHz from centre -> --center-offset -3000000",
        default=0e6,
        type=float,
    )
    parser.add_argument(
        "--octave-cli",
        default=find_default_octave_cli(),
        help="path to octave-cli.exe (default: $OCTAVE_CLI, ../tools/octave-11.3.0-w64/... if present, "
             "or 'octave-cli' from PATH)",
    )
    parser.add_argument(
        "--process-file",
        default=os.environ.get("DJI_PROCESS_FILE", DEFAULT_PROCESS_FILE),
        help="path to patched process_file.m (default: %(default)s)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=0,
        help="optional Octave timeout in seconds (0 = no timeout)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="show Octave diagnostics on stderr even when no bursts were found",
    )
    parser.add_argument(
        "samples",
        help="filename of I/Q sample recording of DroneID signals (must be complex float32)",
        type=str,
    )
    return parser


def run(args):
    samples = os.path.abspath(args.samples)
    if not os.path.isfile(samples):
        raise SystemExit(f"samples file not found: {samples}")
    process_file = os.path.abspath(args.process_file)
    if not os.path.isfile(process_file):
        raise SystemExit(f"process_file.m not found: {process_file}")

    octave_args = [
        args.octave_cli,
        "--quiet",
        "--no-window-system",
        process_file,
        samples,
        str(args.samp_rate),
        str(args.center_offset),
    ]
    print("[octave]", " ".join(octave_args), file=sys.stderr)
    try:
        proc = subprocess.run(
            octave_args,
            capture_output=True,
            timeout=(args.timeout or None),
        )
    except FileNotFoundError:
        raise SystemExit(
            f"octave-cli not found: {args.octave_cli!r}. "
            "Pass --octave-cli PATH or set OCTAVE_CLI."
        )
    stdout = proc.stdout.decode("utf-8", errors="replace")
    stderr = proc.stderr.decode("utf-8", errors="replace")
    if proc.returncode != 0:
        # process_file.m asserts when the ZC correlator found nothing; that is a
        # normal "empty" result for a recording without DroneID bursts.
        if "Did not find any bursts" in stderr:
            if args.verbose and stderr.strip():
                sys.stderr.write(stderr)
            print("no DroneID frames detected")
            return
        sys.stderr.write(stderr)
        sys.stderr.write(stdout)
        raise SystemExit(f"process_file.m failed with exit code {proc.returncode}")

    raw_frames = [line for line in stdout.splitlines() if line.startswith("FRAME")]
    if not raw_frames:
        # keep Octave diagnostics visible for debugging when nothing was decoded
        if args.verbose and stderr.strip():
            sys.stderr.write(stderr)
        print("no DroneID frames detected")
        return

    with tempfile.TemporaryDirectory() as tmpdir:
        frames_txt = os.path.join(tmpdir, "frames.txt")
        with open(frames_txt, "w", encoding="utf-8") as f:
            for frame in raw_frames:
                f.write(frame + "\n")
        out = subprocess.run(
            [sys.executable, DECODE_DJIDRONEID, frames_txt],
            capture_output=True,
        )
        if out.returncode != 0:
            sys.stderr.write(out.stderr.decode("utf-8", errors="replace"))
            raise SystemExit(f"decode_djidroneid.py failed with exit code {out.returncode}")
        decoded = out.stdout.decode("utf-8", errors="replace")
        sys.stdout.write(decoded)
        n_frames = sum(1 for line in decoded.splitlines() if line.strip().startswith("{"))
        print(f"[ok] decoded {n_frames} DroneID frame(s)", file=sys.stderr)


def main():
    args = argument_parser().parse_args()
    run(args)


if __name__ == "__main__":
    main()
