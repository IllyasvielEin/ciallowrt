"""Replay public backports maintenance patches."""
from pathlib import Path
import hashlib, re, subprocess, sys
root=Path(__file__).resolve().parents[2]; work=Path(sys.argv[2]).resolve(); work.mkdir(exist_ok=False)
archive=Path(sys.argv[1])
recipe = (root / "package/kernel/mac80211/Makefile").read_text()
pins = dict(re.findall(r"^(PKG_SOURCE_VERSION|PKG_HASH):=(\S+)$", recipe, re.M))
if hashlib.sha256(archive.read_bytes()).hexdigest() != pins["PKG_HASH"]:
    raise SystemExit("backports archive does not match mac80211 PKG_HASH")
subprocess.run(['tar','--zstd','-xf',str(archive),'-C',str(work)],check=True)
source = work / ("backports-" + pins["PKG_SOURCE_VERSION"])
count = 0
with (work/'replay.log').open('w') as log:
 for group in ['build','subsys','ath','ath5k','ath9k','ath10k','ath11k','ath12k','rt2x00','mt7601u','mwl','brcm','rtl']:
  d=root/'package/kernel/mac80211/patches'/group; series=d/'series'
  patches=([d/x.strip() for x in series.read_text().splitlines() if x.strip() and not x.startswith('#')] if series.exists() else sorted(d.glob('*.patch')))
  for p in patches:
   if group=='ath11k' and p.name.startswith('nss-'): continue
   log.write(str(p.relative_to(root))+'\n');log.flush()
   result=subprocess.run(['patch','--batch','--fuzz=0','-p1','-d',str(source)],input=p.read_bytes(),stdout=log,stderr=subprocess.STDOUT)
   if result.returncode: raise SystemExit(f'failed {p}')
   count+=1
print(f'{count} patches replayed fuzz=0: {source}')
