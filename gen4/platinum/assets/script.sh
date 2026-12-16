#!/usr/bin/env bash
# Produce interpreter bytecode from the script macros. No linker is involved.
set -euo pipefail
compiler="${0%/*}/compile-data.sh"
objcopy=llvm-objcopy
includes=()
directory=.
parent=0
while (($#)); do
    case "$1" in
        -i) includes+=("-I$2"); shift ;;
        --depfile) deps=$2; shift ;;
        --enumproc) enumproc=$2; shift ;;
        --assembler) compiler=$2; shift ;;
        --objcopy) objcopy=$2; shift ;;
        --out-dir) directory=$2; shift ;;
        --parent-dir) parent=1 ;;
        -O|--output) output=$2; shift ;;
        -*) echo "Unknown script argument $1" >&2; exit 2 ;;
        *) input=$1 ;;
    esac
    shift
done
name=${input##*/}
if ((parent)); then
    dir=${input%/*}
    name=${dir##*/}/$name
fi
output=${output:-$directory/${name%.*}}
object=$output.o
trap 'rm -f "$object"' EXIT
# The script format stores whole words, including a zero-filled final word
# when a source ends with an incomplete word (e.g. the Fight Area script).
"$compiler" -MD -MF "$deps" -MT "$output" -E -x assembler-with-cpp "${includes[@]}" "$input" |
    "$enumproc" | { cat; printf '\n.balign 4, 0\n'; } |
    "$compiler" -c -x assembler-with-cpp -o "$object" -
undefined=$(llvm-nm --undefined-only "$object")
if [[ -n "$undefined" ]]; then
    echo "Undefined script symbols in $input: $undefined" >&2
    exit 1
fi
"$objcopy" -O binary "$object" "$output"
