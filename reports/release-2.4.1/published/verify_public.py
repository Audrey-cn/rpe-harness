from pathlib import Path
from hashlib import sha256
import json,sys,tarfile,zipfile
D=Path(__file__).parent
actual,rc,commit,manifest=Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3],Path(sys.argv[4])
release=json.load(open(manifest))
assert release['tag_name']=='v2.4.1' and not release['draft'] and not release['prerelease']
wanted={'rpe_harness-2.4.1-py3-none-any.whl','rpe_harness-2.4.1.tar.gz'}
files={r['name']:r for r in release['assets']}
assert set(files) in (wanted,wanted|{'SHA256SUMS'}), set(files)
def digest(raw):return sha256(raw).hexdigest()
def archive(path):
 if path.name.endswith('.whl'):
  with zipfile.ZipFile(path) as z:
   assert not z.testzip() and len(z.namelist())==len(set(z.namelist()))
   return {n:digest(z.read(n)) for n in z.namelist()}
 with tarfile.open(path,'r:gz') as tar:
  entries=tar.getmembers()
  assert all(m.isfile() and m.name.startswith('rpe_harness-2.4.1/') and '..' not in Path(m.name).parts for m in entries)
  assert len(set(m.name for m in entries))==len(entries)
  return {m.name.split('/',1)[1]:digest(tar.extractfile(m).read()) for m in entries}
result={'commit':commit,'release':release['html_url'],'published_at':release['published_at'],'assets':{}}
for name in sorted(wanted):
 p=actual/name
 row=files[name]
 observed=digest(p.read_bytes())
 assert row['state']=='uploaded' and row['size']==p.stat().st_size
 assert row['digest']=='sha256:'+observed, name
 expected=digest((rc/name).read_bytes())
 same=expected==observed
 downloaded=archive(p)
 approved=archive(rc/name)
 changes=sorted(k for k in set(downloaded)|set(approved) if downloaded.get(k)!=approved.get(k))
 print(name, observed, 'same bytes as candidate:',same,'member differences:',changes[:8])
 assert not changes,name
 if name.endswith('.whl'):
  sources={str(p.relative_to(D/'main/src')):digest(p.read_bytes()) for p in (D/'main/src/rpe_harness').rglob('*.py')}
  assert {n:v for n,v in downloaded.items() if n.endswith('.py')}==sources
  result['verified_python_modules']=len(sources)
 else:
  for key,sha in downloaded.items():
   if key!='PKG-INFO':
    assert sha==digest((D/'main'/key).read_bytes()),key
  result['sdist_files']=len(downloaded)
 result['assets'][name]=dict(sha256=observed,size=row['size'],url=row['browser_download_url'],github_digest=row['digest'],same_bytes_as_candidate=same,archive_members_unchanged=not changes)
sums=''.join(f"{result['assets'][n]['sha256']}  {n}\n" for n in sorted(wanted))
if 'SHA256SUMS' in files:
 assert files['SHA256SUMS']['digest']=='sha256:'+digest(sums.encode())
 assert (actual/'SHA256SUMS').read_bytes()==sums.encode()
(D/'SHA256SUMS').write_text(sums)
(D/'verified.json').write_text(json.dumps(result,indent=2)+'\n')
