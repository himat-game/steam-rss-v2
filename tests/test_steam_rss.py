import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
import steam_rss as r

def state():
    return {"known":{},"queue":{},"snapshots":{},"feeds":{},"watermark":0}

class TestRSS(unittest.TestCase):
    def test_baseline_and_new(self):
        s=state()
        r.reconcile(s,{"1":100},100)
        self.assertFalse(s["queue"]["1"]["new"])
        r.reconcile(s,{"1":101,"2":1},200)
        self.assertTrue(s["queue"]["2"]["new"])
        self.assertEqual(r.partitions(s,200)[0],["2"])
        self.assertTrue(s["queue"]["1"]["changed"])
    def test_retry_independent(self):
        s=state()
        s["known"]={"1":1,"2":2}
        s["queue"]={"1":{"new":True,"tries":1,"due":0},"2":{"new":True,"tries":0,"due":0}}
        self.assertEqual(r.partitions(s,100)[:2],(["2"],["1"]))
    def test_media_and_guid(self):
        s=state()
        d={"name":"Test","screenshots":[{"path_full":"https://example.com/first.jpg"},{"path_full":"https://example.com/second.jpg"}]}
        r.add(s,"new","1",d,"新規公開","desc",100,"new:1")
        r.add(s,"new","1",d,"新規公開","desc",101,"new:1")
        self.assertEqual(len(s["feeds"]["new"]),1)
        root=ET.fromstring(r.rss("new",s["feeds"]["new"]))
        self.assertEqual(root.find(".//{http://search.yahoo.com/mrss/}thumbnail").get("url"),"https://example.com/first.jpg")
        self.assertNotIn(b"<video",r.rss("new",s["feeds"]["new"]))
    def test_updates(self):
        self.assertEqual(len(r.changes({"date":"Coming soon","ja":False,"phase":"upcoming"},{"date":"2027","ja":True,"phase":"upcoming"})),2)
        self.assertEqual(r.changes(None,{"phase":"released"}),[])
    def test_rate_limit_preserves_queue(self):
        s=state()
        r.reconcile(s,{"1":1},100)
        stats={"attempted":0,"published":0,"updates":0,"success":0,"failed":0,"non_game":0}
        with patch.object(r,"detail",side_effect=r.RateLimited):
            with self.assertRaises(r.RateLimited): r.process(s,"1",100,stats)
        self.assertIn("1",s["queue"])
        self.assertEqual(s["queue"]["1"]["tries"],0)

if __name__=="__main__":
    unittest.main()
