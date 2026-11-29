"""screen-censor: capture the screen, detect NSFW content / blocked text, draw a censor overlay."""
import cv2

# OpenCV spreads every small operation over all cores (24 here) and its idle threads spin. With
# capture, following and drawing running up to 60 times a second per monitor, that burned ~5
# cores. One thread each is barely slower (monitors already run in parallel) at a fraction of
# the CPU: following boxes 540% -> ~150% of a core, graphics capture 47% -> 15%.
cv2.setNumThreads(1)
