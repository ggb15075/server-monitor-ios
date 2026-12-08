#!/bin/bash
# Vendored unchanged from xykt/NetQuality, AGPL-3.0.
# Commit: 709e7670e9b2c8be7fa6cfbfb1d606c789dd5ad9
nexttrace_route(){
local domain="$1"
local rmode="$2"
local rnum="$3"
local ipv="$4"
local tmode
case "$rmode" in
1)tmode="--tcp";;
2)tmode="--udp"
esac
local output
local max_retries=10
local retry_delay=5
local retry_count=0
while [[ $retry_count -lt $max_retries ]];do
output=$(timeout -s SIGKILL 50 nexttrace -p 80 -q 8 -"$ipv" "$tmode" --psize 1400 "$domain" 2>/dev/null)
[[ $output != *"*please try again later*"* && $output == *"traceroute to"* ]]&&break
retry_count=$((retry_count+1))
[[ $retry_count -lt $max_retries ]]&&sleep "$retry_delay"
done
output=$(echo "$output"|sed 's/\x1b\[[0-9;]*m//g')
echo "$output"|awk -v rnum="$rnum" '
    {
        if ($1 ~ /^[0-9]+$/) {
            hop = $1
            ip = $2
            if (ip != "*") {
                as = ""
                bracket = ""
                desc = ""
                ms = ""
                # Extract AS information
                for (i = 3; i <= NF; i++) {
                    if ($i ~ /^AS[0-9]+/) {
                        as = $i
                    } else if ($i ~ /^\[.*\]$/) {
                        bracket = $i
                    } else {
                        desc = desc " " $i
                    }
                }
                # 去除 desc 开头的空格
                sub(/^ /, "", desc)
                # Get the first millisecond value from the next line
                getline next_line
                if (next_line ~ /[0-9]+\.[0-9]+ ms/) {
                    match(next_line, /[0-9]+\.[0-9]+ ms/)
                    ms = substr(next_line, RSTART, RLENGTH)
                    gsub(/ /, "", ms)
                }
                # Print the formatted result
                printf "|%s|%s|%s|%s|%s|%s|%s|\n", rnum, hop, ms, ip, as, bracket, desc
            }
        }
    }'
}

nexttrace_route "$@"
