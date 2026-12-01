#!/usr/bin/env bash
# Assemble the 60s ONE-TOLOGY film from ElevenLabs outputs in ./assets
#   assets/c1..c8.mp4  scene clips   assets/v1..v8.mp3  dialogue   assets/bgm.mp3  music
set -euo pipefail
cd "$(dirname "$0")"
A=assets
DUR=(5 5 7 8 10 8 9 8)               # scene lengths (sum = 60)
VO=(0.5 5.2 10.8 18.3 26.5 36.2 44.5 53.4)  # dialogue start times (s)

mkdir -p build
# 1) normalize every clip to 1280x720 / 24fps / exact length
FREEZE=2                              # last scene: play 6s of motion, then hold the frame
for i in $(seq 1 8); do
  d=${DUR[$((i-1))]}; play=$d
  [ "$i" = 8 ] && play=$((d-FREEZE))
  ffmpeg -y -loglevel error -t $play -i $A/c$i.mp4 \
    -vf "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,fps=24,tpad=stop_mode=clone:stop_duration=$d,trim=duration=$d,setsar=1" \
    -an -c:v libx264 -preset medium -crf 18 -pix_fmt yuv420p build/n$i.mp4
done
printf "file 'n%d.mp4'\n" 1 2 3 4 5 6 7 8 > build/list.txt
ffmpeg -y -loglevel error -f concat -safe 0 -i build/list.txt -c copy build/video.mp4

# 2) audio: dialogue placed on the timeline over ducked BGM
inputs=(-i $A/bgm.mp3); filt="[0:a]volume=0.28,afade=t=out:st=57.5:d=2.5,atrim=0:60[bg];"; mix="[bg]"
for i in $(seq 1 8); do
  inputs+=(-i $A/v$i.mp3)
  ms=$(awk "BEGIN{print int(${VO[$((i-1))]}*1000)}")
  filt+="[$i:a]adelay=${ms}|${ms},volume=1.6[v$i];"; mix+="[v$i]"
done
filt+="${mix}amix=inputs=9:normalize=0:duration=first,alimiter=limit=0.95[a]"
ffmpeg -y -loglevel error "${inputs[@]}" -filter_complex "$filt" -map "[a]" -t 60 build/audio.m4a

# 3) burn Korean captions + mux
ffmpeg -y -loglevel error -i build/video.mp4 -i build/audio.m4a \
  -vf "ass=captions.ass:fontsdir=fonts,fade=t=in:st=0:d=0.4,fade=t=out:st=59.3:d=0.7" \
  -c:v libx264 -preset medium -crf 18 -pix_fmt yuv420p -c:a aac -b:a 192k -shortest \
  ONE-TOLOGY_60s.mp4
echo "done: $(pwd)/ONE-TOLOGY_60s.mp4"
