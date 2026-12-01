"""Check that the R2 keys in .env can read the bucket. Prints one 'R2 ...' line; exit 0 ok, 2 not usable.
Never prints the keys. Replace R2_ACCESS_KEY_ID / R2_SECRET_ACCESS_KEY in .env with a new Cloudflare R2 API token
(Object Read & Write on the bucket) if this reports the keys are rejected."""
import os
import re
import sys
from pathlib import Path

ENV = Path(__file__).resolve().parent / '.env'


def main():
    if ENV.exists():
        for line in ENV.read_text(encoding='utf-8').splitlines():
            m = re.match(r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$', line)
            if m and not line.lstrip().startswith('#') and m.group(2):
                os.environ.setdefault(m.group(1), m.group(2).strip('"\''))
    names = ('R2_ENDPOINT_URL', 'R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY', 'R2_BUCKET_NAME')
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        print('R2 ERROR missing in .env: ' + ', '.join(missing))
        return 2
    import boto3
    from botocore.exceptions import ClientError, BotoCoreError
    s3 = boto3.client('s3', endpoint_url=os.environ['R2_ENDPOINT_URL'], region_name='auto',
                      aws_access_key_id=os.environ['R2_ACCESS_KEY_ID'],
                      aws_secret_access_key=os.environ['R2_SECRET_ACCESS_KEY'])
    try:
        s3.list_objects_v2(Bucket=os.environ['R2_BUCKET_NAME'], MaxKeys=1)
    except ClientError as e:
        code = e.response.get('Error', {}).get('Code', '?')
        hint = (' - the R2 API token was revoked or deleted; create a new one in Cloudflare and put it in .env'
                if code in ('Unauthorized', '401', '403', 'AccessDenied', 'InvalidAccessKeyId', 'SignatureDoesNotMatch') else '')
        print(f'R2 ERROR keys rejected ({code}){hint}')
        return 2
    except BotoCoreError as e:
        print(f'R2 ERROR could not reach R2 ({type(e).__name__})')
        return 2
    print('R2 OK bucket ' + os.environ['R2_BUCKET_NAME'] + ' readable')
    return 0


if __name__ == '__main__':
    sys.exit(main())
