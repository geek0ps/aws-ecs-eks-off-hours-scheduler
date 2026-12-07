"""Runs the four Lambda handlers against in-memory fakes of ECS, EKS and DynamoDB. No AWS account or boto3 needed: python3 tests/test_scheduler.py"""
import os, sys, types, importlib, copy

# --- fake botocore / boto3 -------------------------------------------------
class ClientError(Exception):
    def __init__(self, code, op="op"):
        self.response = {"Error": {"Code": code, "Message": code}}
        super().__init__(code)
botocore = types.ModuleType("botocore"); exc = types.ModuleType("botocore.exceptions")
exc.ClientError = ClientError; botocore.exceptions = exc
sys.modules["botocore"] = botocore; sys.modules["botocore.exceptions"] = exc

class Table:
    def __init__(self): self.items = {}
    def put_item(self, Item, ConditionExpression=None):
        k = (Item["resource_type"], Item["resource_arn"])
        if ConditionExpression and k in self.items: raise ClientError("ConditionalCheckFailedException")
        self.items[k] = dict(Item)
    def query(self, KeyConditionExpression, ExpressionAttributeValues, ExclusiveStartKey=None):
        t = ExpressionAttributeValues[":t"]
        rows = sorted([v for (rt, _), v in self.items.items() if rt == t], key=lambda r: r["resource_arn"])
        if ExclusiveStartKey: rows = [r for r in rows if r["resource_arn"] > ExclusiveStartKey["resource_arn"]]
        page = rows[:2]  # small pages to exercise pagination; key-based like DynamoDB
        out = {"Items": [dict(r) for r in page]}
        if len(rows) > 2: out["LastEvaluatedKey"] = {"resource_type": t, "resource_arn": page[-1]["resource_arn"]}
        return out
    def delete_item(self, Key): self.items.pop((Key["resource_type"], Key["resource_arn"]))

class Paginator:
    def __init__(self, pages): self.pages = pages
    def paginate(self, **kw): return self.pages(**kw)

class ECS:
    def __init__(self, n): self.svc = {f"arn:svc/{i:02d}": (i % 3) for i in range(n)}  # every 3rd at 0
    def get_paginator(self, name):
        def pages(cluster):
            arns = sorted(self.svc)
            for i in range(0, len(arns), 10): yield {"serviceArns": arns[i:i+10]}
        return Paginator(pages)
    def describe_services(self, cluster, services):
        assert len(services) <= 10
        return {"services": [{"serviceArn": a, "desiredCount": self.svc[a]} for a in services]}
    def update_service(self, cluster, service, desiredCount):
        if service == "arn:svc/04" and getattr(self, "fail", False): raise ClientError("ServiceNotActiveException")
        self.svc[service] = desiredCount

class EKS:
    def __init__(self):
        self.ng = {"ng-a": {"minSize": 2, "maxSize": 5, "desiredSize": 3}, "ng-b": {"minSize": 0, "maxSize": 1, "desiredSize": 0}, "ng-c": {"minSize": 1, "maxSize": 4, "desiredSize": 1}}
    def get_paginator(self, name):
        def pages(clusterName): yield {"nodegroups": sorted(self.ng)}
        return Paginator(pages)
    def describe_nodegroup(self, clusterName, nodegroupName):
        return {"nodegroup": {"nodegroupArn": f"arn:ng/{clusterName}/{nodegroupName}", "scalingConfig": dict(self.ng[nodegroupName])}}
    def update_nodegroup_config(self, clusterName, nodegroupName, scalingConfig):
        assert scalingConfig["maxSize"] >= 1
        self.ng[nodegroupName] = dict(scalingConfig)

TABLE, ECSC, EKSC = Table(), ECS(25), EKS()
boto3 = types.ModuleType("boto3")
boto3.client = lambda s: {"ecs": ECSC, "eks": EKSC}[s]
boto3.resource = lambda s: types.SimpleNamespace(Table=lambda name: TABLE)
sys.modules["boto3"] = boto3

os.environ.update(CONFIG_TABLE="t", ECS_CLUSTER_NAMES="dev", EKS_CLUSTER_NAMES="dev")
sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "lambda")); s = importlib.import_module("scheduler")

# --- ECS: 25 services (more than one page) ---
orig = dict(ECSC.svc)
r = s.ecs_scale_down({}, None)
assert all(v == 0 for v in ECSC.svc.values()), "all ECS services at 0"
assert len(r["changed"]) == sum(1 for v in orig.values() if v) and len(r["skipped"]) == sum(1 for v in orig.values() if not v)
s.ecs_scale_down({}, None)  # second run must not overwrite stored sizes with 0
s.ecs_scale_up({}, None)
assert ECSC.svc == orig, "ECS restored exactly"
assert not [k for k in TABLE.items if k[0] == "ecs_service"]

# --- ECS partial failure: raises, keeps record, retry succeeds ---
s.ecs_scale_down({}, None); ECSC.fail = True
try: s.ecs_scale_up({}, None); raise AssertionError("should raise")
except RuntimeError as e: assert "arn:svc/04" in str(e)
assert ("ecs_service", "arn:svc/04") in TABLE.items
ECSC.fail = False; s.ecs_scale_up({}, None); assert ECSC.svc == orig

# --- EKS ---
eorig = copy.deepcopy(EKSC.ng)
r = s.eks_scale_down({}, None)
assert r["skipped"] == ["arn:ng/dev/ng-b"], r
assert EKSC.ng["ng-a"] == {"minSize": 0, "maxSize": 5, "desiredSize": 0}
s.eks_scale_down({}, None)
s.eks_scale_up({}, None)
assert EKSC.ng == eorig, (EKSC.ng, eorig)
assert not TABLE.items
print("all scheduler tests passed")
