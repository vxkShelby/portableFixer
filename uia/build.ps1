# Two frozen builds that differ only in the faulthandler line, signed with a key made here.
$ErrorActionPreference = "Stop"
$seed = python -c "import base64,os;print(base64.b64encode(os.urandom(32)).decode())"
$pub = python -c "import base64,sys;from nacl.signing import SigningKey as S;print(base64.b64encode(bytes(S(base64.b64decode(sys.argv[1])).verify_key)).decode())" $seed
python -c "import re,sys;p='portablefix/signing.py';s=open(p,encoding='utf-8').read();n=re.sub(r'b64decode\(\x22[^\x22]+=\x22\)','b64decode(\x22'+sys.argv[1]+'\x22)',s,count=1);assert n!=s;open(p,'w',encoding='utf-8').write(n)" $pub
if ($LASTEXITCODE) { exit 1 }
foreach ($v in "after", "before") {
  if ($v -eq "before") {
    python -c "p='portablefix/diagnostics.py';s=open(p,encoding='utf-8').read();n=s.replace('all_threads=False','all_threads=True');assert n!=s;open(p,'w',encoding='utf-8').write(n)"
    if ($LASTEXITCODE) { exit 1 }
  }
  .\scripts\build.ps1 -Phase build -NoEngine
  $env:PORTABLEFIX_RELEASE_SIGNING_KEY = $seed
  python scripts/sign_release.py Data/SHA256SUMS
  if ($LASTEXITCODE) { exit 1 }
  $env:PORTABLEFIX_RELEASE_SIGNING_KEY = $null
  New-Item -ItemType Directory -Force "out\$v\Data" | Out-Null
  Copy-Item App, Modules, Vendor, PortableFix.cmd, portablefix.ico "out\$v" -Recurse
  Copy-Item Data\SHA256SUMS "out\$v\Data"
}
