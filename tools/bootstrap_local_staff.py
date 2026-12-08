"""Provision only missing local job accounts; never reset an existing employee password."""
import argparse,json,secrets,sys
from pathlib import Path
from uuid import uuid5,NAMESPACE_URL
from dotenv import dotenv_values,set_key

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'bridge'))
from core_accounts import CoreAccounts,ROSTER
from service_accounts import password_hash

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir',type=Path,default=ROOT/'bridge/data')
    parser.add_argument('--env-file',type=Path,default=ROOT/'bridge/.env')
    parser.add_argument('--credentials-file',type=Path,default=ROOT/'.secrets/employee-onboarding.txt')
    args=parser.parse_args();args.data_dir.mkdir(parents=True,exist_ok=True)
    accounts=CoreAccounts(args.data_dir/'core-accounts.db');entries=[]
    for prefix,name,roles in ROSTER:
        login=prefix+'@entryx.kz'
        with accounts.connect() as db:existing=db.execute('SELECT password_hash FROM core_accounts WHERE login=?',(login,)).fetchone()
        if existing and existing['password_hash']:continue
        password=secrets.token_urlsafe(18)
        accounts.save(login,name,roles,'local-setup',active=True,password=password)
        entries.append({'name':name,'login':login,'password':password,'section':'Core'})
    env=dotenv_values(args.env_file)
    if not (env.get('SERVICE_SUPABASE_URL') and env.get('SERVICE_SUPABASE_KEY')):
        set_key(str(args.env_file),'SERVICE_SOURCE','local')
        from service_local import LocalServiceClient
        LocalServiceClient(args.data_dir/'service-source.db',args.data_dir/'service-media')
        path=args.data_dir/'service-accounts.json'
        document=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'users':[]}
        for login,name in [('service-dmitry','Дмитрий'),('service-alexander','Александр')]:
            if any(u['login']==login for u in document['users']):continue
            password=secrets.token_urlsafe(18)
            document['users'].append({'login':login,'name':name,'role':'technician',
                'profile_id':str(uuid5(NAMESPACE_URL,'entryx-service-installer:'+name)),'password_hash':password_hash(password)})
            entries.append({'name':name,'login':login,'password':password,'section':'Сервис'})
        path.write_text(json.dumps(document,ensure_ascii=False,indent=2),encoding='utf-8')
    if entries:
        args.credentials_file.parent.mkdir(parents=True,exist_ok=True)
        with args.credentials_file.open('a',encoding='utf-8') as output:
            output.write('\nНовые локальные учётные записи. Передайте пароль сотруднику лично.\n')
            for entry in entries:output.write(f"{entry['section']} · {entry['name']}\nЛогин: {entry['login']}\nПароль: {entry['password']}\n\n")
    print(f'Created {len(entries)} local accounts; credentials saved privately. Existing accounts preserved.')

if __name__=='__main__':main()
