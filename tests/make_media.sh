#!/bin/bash
# Build deterministic test media: a 9:16 clip, a 16:9 clip and a music bed.
set -e
OUT=${1:-/tmp/media}
mkdir -p "$OUT"
FF=${FFMPEG:-ffmpeg}

FONT=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf

# A: 1080x1920 30fps 40s, moving test pattern + timecode + a tone bed
$FF -v error -y \
  -f lavfi -i "testsrc2=s=1080x1920:r=30:d=40" \
  -f lavfi -i "sine=frequency=330:sample_rate=48000:duration=40" \
  -filter_complex "[0:v]drawtext=fontfile=$FONT:text='CLIP A  %{pts\:hms}':fontsize=54:fontcolor=white:box=1:boxcolor=black@0.6:boxborderw=12:x=60:y=60,format=yuv420p[v];[1:a]volume=0.25,tremolo=f=3:d=0.7[a]" \
  -map "[v]" -map "[a]" -c:v libx264 -preset veryfast -crf 24 -pix_fmt yuv420p \
  -c:a aac -b:a 128k -shortest "$OUT/clipA.mp4"

# B: 1920x1080 30fps 20s, different colour so a crossfade is visible
$FF -v error -y \
  -f lavfi -i "smptebars=s=1920x1080:r=30:d=20" \
  -f lavfi -i "sine=frequency=520:sample_rate=48000:duration=20" \
  -filter_complex "[0:v]drawtext=fontfile=$FONT:text='CLIP B  %{pts\:hms}':fontsize=72:fontcolor=white:box=1:boxcolor=black@0.6:boxborderw=14:x=80:y=80,format=yuv420p[v];[1:a]volume=0.2[a]" \
  -map "[v]" -map "[a]" -c:v libx264 -preset veryfast -crf 24 -pix_fmt yuv420p \
  -c:a aac -b:a 128k -shortest "$OUT/clipB.mp4"

# music: 60s, a few chords so ducking is audible/measurable
$FF -v error -y -f lavfi -i "sine=frequency=220:duration=60:sample_rate=48000" \
  -f lavfi -i "sine=frequency=277:duration=60:sample_rate=48000" \
  -f lavfi -i "sine=frequency=330:duration=60:sample_rate=48000" \
  -filter_complex "[0:a][1:a][2:a]amix=inputs=3:normalize=1,tremolo=f=0.5:d=0.4,volume=0.5[a]" \
  -map "[a]" -c:a aac -b:a 160k "$OUT/music.m4a"

# a still image for Ken Burns / thumbnail checks
$FF -v error -y -f lavfi -i "testsrc2=s=1440x1080:r=1:d=1" -frames:v 1 "$OUT/still.png"

ls -lh "$OUT"
for f in "$OUT/clipA.mp4" "$OUT/clipB.mp4" "$OUT/music.m4a"; do
  echo "== $f"
  ffprobe -v error -show_entries stream=codec_type,width,height,r_frame_rate:format=duration -of default=nw=1 "$f"
done
