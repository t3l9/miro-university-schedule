"""A release's static bytes are frozen and addressed by their content digest."""
import hashlib
import mimetypes
from pathlib import Path
from starlette.responses import Response
from starlette.staticfiles import StaticFiles


class Assets:
    def __init__(self,directory):
        root=Path(directory)
        self.files={path.relative_to(root).as_posix():path.read_bytes() for path in sorted(root.rglob('*')) if path.is_file()}
        digest=hashlib.sha256()
        for name,value in self.files.items():
            digest.update(name.encode());digest.update(b'\0');digest.update(hashlib.sha256(value).digest())
        self.version=digest.hexdigest()

    def page(self,name):
        body=self.files[name].decode().replace('/static/','/static/'+self.version+'/')
        return Response(body,media_type='text/html',headers={'Cache-Control':'no-cache'})

    def response(self,name,request):
        if name not in self.files:return Response(status_code=404,headers={'Cache-Control':'no-cache'})
        body=self.files[name];etag='"'+hashlib.sha256(body).hexdigest()+'"'
        headers={'Cache-Control':'public, max-age=31536000, immutable','ETag':etag}
        tags=[tag.strip().removeprefix('W/') for tag in request.headers.get('if-none-match','').split(',')]
        if etag in tags or '*' in tags:return Response(status_code=304,headers=headers)
        headers['Content-Length']=str(len(body))
        return Response(b'' if request.method=='HEAD' else body,media_type=mimetypes.guess_type(name)[0] or 'application/octet-stream',headers=headers)


class RevalidatedStaticFiles(StaticFiles):
    async def get_response(self,path,scope):
        response=await super().get_response(path,scope)
        response.headers['Cache-Control']='no-cache'
        return response
