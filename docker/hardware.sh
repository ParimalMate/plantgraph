#!/bin/sh
# One line about this computer, for results.json. No personal details.
if [ "$(uname)" = Darwin ]; then
    memory=$(($(sysctl -n hw.memsize) / 1073741824))
    echo "$(sysctl -n machdep.cpu.brand_string), $(sysctl -n hw.ncpu) cores, $memory GB, macOS $(sw_vers -productVersion)"
else
    memory=$(($(awk '/MemTotal/ {print $2}' /proc/meminfo) / 1048576))
    echo "$(sed -n 's/^model name.*: //p' /proc/cpuinfo | head -1), $(nproc) cores, $memory GB, $(uname -sr)"
fi
