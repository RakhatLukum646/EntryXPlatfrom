"""Copy Storage objects from an explicit snapshot manifest. Read-only source access.
Source credentials are environment variables, never CLI arguments or output.
Destination object names follow service_files.PrivateFiles; SHA256 index is durable.
"""
import argparse
import concurrent.futures
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import quote,urlsplit
import httpx
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bridge'))
from service_files import PrivateFiles


def migrate(manifest,destination,url,key,workers=4,transport=None):
    parsed=urlsplit(url)
    if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('Source must be an HTTPS origin')
    objects=json.loads(Path(manifest).read_text(encoding='utf-8'))
    store=PrivateFiles(destination)
    index_path=store.root/'migration-index.json'
    old=json.loads(index_path.read_text(encoding='utf-8')) if index_path.exists() else {}
    identifiers={item['bucket']+'/'+item['name'] for item in objects}
    index={k:v for k,v in old.items() if k in identifiers};failures=[];done=0
    headers={'apikey':key}
    if not key.startswith('sb_secret_'):headers['Authorization']='Bearer '+key
    with httpx.Client(headers=headers,timeout=httpx.Timeout(120,connect=15),trust_env=False,follow_redirects=False,transport=transport) as client:
        def transfer(item):
            bucket,name=item['bucket'],item['name'];identifier=bucket+'/'+name
            target=store.path(bucket,name)
            previous=old.get(identifier)
            if target.is_file() and previous and target.stat().st_size==item['size'] and previous.get('source_etag')==item.get('etag'):
                with target.open('rb') as stream:digest=hashlib.file_digest(stream,'sha256').hexdigest()
                if digest==previous['sha256']:return identifier,previous
            if target.exists():raise ValueError('Destination object already exists without a matching verified index')
            target.parent.mkdir(parents=True,exist_ok=True)
            partial=target.with_suffix('.partial')
            for attempt in range(3):
                try:
                    hasher=hashlib.sha256();size=0
                    with client.stream('GET',url.rstrip('/')+'/storage/v1/object/authenticated/'+quote(bucket,safe='')+'/'+quote(name,safe='/')) as response:
                        response.raise_for_status()
                        with partial.open('wb') as stream:
                            for chunk in response.iter_bytes(256*1024):
                                stream.write(chunk);hasher.update(chunk);size+=len(chunk)
                        if size!=item['size']:raise ValueError('Source size changed since database snapshot')
                        etag=response.headers.get('etag','').strip('"')
                        expected=str(item.get('etag') or '').strip('"')
                        if expected and etag and etag!=expected:raise ValueError('Source ETag changed since database snapshot')
                    partial.replace(target)
                    return identifier,{'bytes':size,'sha256':hasher.hexdigest(),'source_etag':item.get('etag')}
                except (httpx.HTTPError,OSError):
                    partial.unlink(missing_ok=True)
                    if attempt==2:raise
                    time.sleep(attempt+1)
                except Exception:
                    partial.unlink(missing_ok=True);raise
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
            futures={executor.submit(transfer,item):i for i,item in enumerate(objects)}
            for future in concurrent.futures.as_completed(futures):
                try:
                    identifier,result=future.result();index[identifier]=result
                    temporary=index_path.with_suffix('.tmp')
                    temporary.write_text(json.dumps(index,ensure_ascii=False,indent=2),encoding='utf-8');temporary.replace(index_path)
                except Exception as error:
                    # Object names can contain resident information; expose only manifest position/type.
                    failures.append({'manifest_index':futures[future],'error_type':type(error).__name__})
                    item=objects[futures[future]]
                    index.pop(item['bucket']+'/'+item['name'],None)
                    temporary=index_path.with_suffix('.tmp')
                    temporary.write_text(json.dumps(index,ensure_ascii=False,indent=2),encoding='utf-8');temporary.replace(index_path)
                done+=1
                if done%25==0 or done==len(objects):print(f'Objects processed: {done}/{len(objects)}; verified: {len(index)}; errors: {len(failures)}',flush=True)
    report={'expected':len(objects),'verified':len(index),'bytes':sum(v['bytes'] for v in index.values()),'failures':failures}
    (store.root/'migration-report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    if failures:raise RuntimeError('Some objects could not be copied; see the private migration report')
    return report

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',required=True);parser.add_argument('--destination',required=True)
    parser.add_argument('--workers',type=int,default=4)
    args=parser.parse_args()
    migrate(args.manifest,args.destination,os.environ['SOURCE_SUPABASE_URL'],os.environ['SOURCE_SUPABASE_KEY'],args.workers)
