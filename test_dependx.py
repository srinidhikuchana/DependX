import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
import httpx
import main
import simulate


class Tests(unittest.TestCase):
    def test_demo(self):
        data = TestClient(main.app).post("/scan",json={"demo":True}).json()
        self.assertEqual(len(data["rows"][0]["paths"]),4)
        self.assertIn("urllib3<3",data["rows"][1]["issues"][0])

    def test_pins(self):
        notes = []
        self.assertEqual(main.parse("-r more.txt\nmy_pkg==1",notes),{"my-pkg":"1"})
        self.assertTrue(notes)

    def test_relative_cycle(self):
        paths = main.impact({"pkg/a.py":"from . import b","pkg/b.py":"import yaml\nfrom . import a"},["pyyaml"],[])
        self.assertEqual(paths["pyyaml"][-1],["pyyaml","pkg/b.py","pkg/a.py"])

    def test_rejection(self):
        for data in ({"repo":"http://invalid.com/xx"},{"body":"a==1\na==2"},{"body":"a>=2","snapshot":"a==1"}):
            self.assertEqual(TestClient(main.app).post("/scan",json=data).status_code,422)

    def test_sim(self):
        self.assertEqual(simulate.prepare("a==1\nb==2","a","2")[1],b"a==2\nb==2")
        with self.assertRaises(ValueError):
            simulate.prepare("-r other.txt","a","2")

    def test_connections(self):
        def mock(req):
            u = str(req.url)
            if "api.github.com" in u:
                data = {"tree":[{"type":"blob","path":p,"size":15} for p in ("requirements.txt","main.py")]}
            elif "raw.githubusercontent" in u:
                return httpx.Response(200,text="a==1.0" if u.endswith("txt") else "import a")
            elif "osv.dev" in u:
                if b"1.1" in req.content:
                    return httpx.Response(503)
                data = {"results":[{"vulns":[{"id":"TEST"}]}]}
            else:
                data = {"info":{"version":"1.1"}}
            return httpx.Response(200,json=data)
        client = httpx.AsyncClient(transport=httpx.MockTransport(mock))
        with patch.object(main.httpx,"AsyncClient",return_value=client):
            response = TestClient(main.app).post("/scan",json={"repo":"owner/repo"})
            row = response.json()["rows"][0]
            self.assertEqual(row["paths"],[["a","main.py"]])
            self.assertEqual(row["alerts"],["TEST"])
            self.assertIn("Candidate advisory check unavailable",row["issues"])

    def test_docker_stages(self):
        with patch("simulate.subprocess.run") as cmd:
            cmd.return_value.returncode = 0
            self.assertEqual(simulate.run(b"a==1",b"source"),"Passed")
            calls = cmd.call_args_list
            self.assertEqual(len(calls),4)
            self.assertIn("--network=none",calls[2].args[0])
            self.assertEqual(calls[3].args[0][:3],["docker","volume","rm"])

    def test_ranges(self):
        payload = {"body":"streamlit>=1.32.0\nrequests>=2.31.0\nscikit-learn","files":{"app.py":"import streamlit, requests, sklearn"}}
        with patch.dict("os.environ",{"DEPENDX_OFFLINE":"1"}):
            client = TestClient(main.app)
            rows = client.post("/scan",json=payload).json()["rows"]
            self.assertEqual(len(rows),3)
            self.assertTrue(all(r["unresolved"] and r["paths"] and r["score"] is None for r in rows))
            payload["snapshot"]="requests==2.32.3\nother==2.3"
            rows = client.post("/scan",json=payload).json()["rows"]
            self.assertEqual([r["current"] for r in rows if not r["unresolved"]],["2.32.3"])

class NestedTests(unittest.IsolatedAsyncioTestCase):
    async def test_nested(self):
        paths = [".venv/requirements.txt","PageProof/requirements.txt","PageProof/app.py","other.py"]
        def mock(req):
            if req.url.host=="api.github.com":
                return httpx.Response(200,json={"tree":[{"path":p,"size":45,"type":"blob"} for p in paths]})
            self.assertIn("/PageProof/HEAD/PageProof/",req.url.path)
            return httpx.Response(200,text="pypdf==6.21.4\npython-dotenv==1.2.2" if req.url.path.endswith(".txt") else "import pypdf")
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock)) as c:
            _,body,files = await main.github(c,"srinidhikuchana/PageProof",[])
            self.assertEqual(list(files),["app.py"])
            self.assertEqual(len(main.parse(body,[])),2)
            paths.append("second/requirements.txt")
            with self.assertRaises(main.HTTPException):
                await main.github(c,"srinidhikuchana/PageProof",[])
