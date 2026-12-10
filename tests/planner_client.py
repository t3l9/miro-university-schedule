"""Client workflow: read the latest ETag before replacing a server snapshot."""
from fastapi.testclient import TestClient


class PlannerClient(TestClient):
    def request(self,method,url,**kwargs):
        path=str(url)
        replacing=(method.upper() in ('PUT','DELETE') or path=='/api/planner/import' or path.endswith('/restore'))
        if replacing and path.startswith('/api/planner'):
            headers=dict(kwargs.get('headers') or {})
            if not any(key.lower()=='if-match' for key in headers):
                current=super().request('GET','/api/planner')
                headers['If-Match']=current.headers['etag']
            kwargs['headers']=headers
        return super().request(method,url,**kwargs)
