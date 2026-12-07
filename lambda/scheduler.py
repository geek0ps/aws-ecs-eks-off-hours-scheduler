"""Scale ECS services and EKS managed node groups to zero off-hours, then restore them.

Four Lambda handlers share this file:

    ecs_scale_down / ecs_scale_up   ECS services in ECS_CLUSTER_NAMES
    eks_scale_down / eks_scale_up   EKS managed node groups in EKS_CLUSTER_NAMES

Scale-down records each resource's current size in DynamoDB before setting it to
zero. Scale-up puts back exactly what was recorded, then deletes the record.

Table key: resource_type (hash) + resource_arn (range).
    resource_type = "ecs_service"    one item per ECS service
    resource_type = "eks_nodegroup"  one item per EKS managed node group

A record is only written if none exists for that resource, so running
scale-down twice never overwrites the real size with zero.
"""

import json
import logging
import os

import boto3
from botocore.exceptions import ClientError

log = logging.getLogger()
log.setLevel(logging.INFO)

ECS_SERVICE = "ecs_service"
EKS_NODEGROUP = "eks_nodegroup"


def _table():
    return boto3.resource("dynamodb").Table(os.environ["CONFIG_TABLE"])


def _clusters(var):
    return [c.strip() for c in os.environ.get(var, "").split(",") if c.strip()]


def _remember(table, item):
    """Store the original size. Returns False if a record already exists."""
    try:
        table.put_item(Item=item, ConditionExpression="attribute_not_exists(resource_arn)")
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def _records(table, resource_type):
    kwargs = {
        "KeyConditionExpression": "resource_type = :t",
        "ExpressionAttributeValues": {":t": resource_type},
    }
    while True:
        page = table.query(**kwargs)
        yield from page["Items"]
        if "LastEvaluatedKey" not in page:
            return
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _forget(table, item):
    table.delete_item(Key={"resource_type": item["resource_type"], "resource_arn": item["resource_arn"]})


def _result(action, done, skipped, failed):
    summary = {"action": action, "changed": done, "skipped": skipped, "failed": failed}
    log.info(json.dumps(summary))
    if failed:
        # Fail the invocation so the error shows in Lambda metrics and alarms.
        raise RuntimeError(f"{action}: {len(failed)} resource(s) failed: {failed}")
    return summary


# ---------------------------------------------------------------- ECS


def _ecs_services(ecs, cluster):
    arns = []
    for page in ecs.get_paginator("list_services").paginate(cluster=cluster):
        arns.extend(page["serviceArns"])
    for i in range(0, len(arns), 10):  # DescribeServices takes at most 10
        yield from ecs.describe_services(cluster=cluster, services=arns[i : i + 10])["services"]


def ecs_scale_down(event, context):
    ecs, table = boto3.client("ecs"), _table()
    done, skipped, failed = [], [], []
    for cluster in _clusters("ECS_CLUSTER_NAMES"):
        try:
            services = list(_ecs_services(ecs, cluster))
        except ClientError as e:
            log.error("listing services in %s: %s", cluster, e)
            failed.append(cluster)
            continue
        for svc in services:
            arn = svc["serviceArn"]
            if svc["desiredCount"] == 0:
                skipped.append(arn)
                continue
            try:
                _remember(table, {
                    "resource_type": ECS_SERVICE,
                    "resource_arn": arn,
                    "cluster_name": cluster,
                    "desired_count": svc["desiredCount"],
                })
                ecs.update_service(cluster=cluster, service=arn, desiredCount=0)
                done.append(arn)
            except ClientError as e:
                log.error("scaling down %s: %s", arn, e)
                failed.append(arn)
    return _result("ecs_scale_down", done, skipped, failed)


def ecs_scale_up(event, context):
    ecs, table = boto3.client("ecs"), _table()
    done, failed = [], []
    for item in _records(table, ECS_SERVICE):
        arn = item["resource_arn"]
        try:
            ecs.update_service(cluster=item["cluster_name"], service=arn, desiredCount=int(item["desired_count"]))
            _forget(table, item)
            done.append(arn)
        except ClientError as e:
            log.error("restoring %s: %s", arn, e)
            failed.append(arn)
    return _result("ecs_scale_up", done, [], failed)


# ---------------------------------------------------------------- EKS
#
# Node groups are resized through the EKS API (UpdateNodegroupConfig), not by
# editing the Auto Scaling group: EKS owns that ASG and reconciles it back to
# the node group's own scaling config.


def eks_scale_down(event, context):
    eks, table = boto3.client("eks"), _table()
    done, skipped, failed = [], [], []
    for cluster in _clusters("EKS_CLUSTER_NAMES"):
        try:
            names = []
            for page in eks.get_paginator("list_nodegroups").paginate(clusterName=cluster):
                names.extend(page["nodegroups"])
        except ClientError as e:
            log.error("listing node groups in %s: %s", cluster, e)
            failed.append(cluster)
            continue
        for name in names:
            try:
                ng = eks.describe_nodegroup(clusterName=cluster, nodegroupName=name)["nodegroup"]
                arn, sc = ng["nodegroupArn"], ng["scalingConfig"]
                if sc["desiredSize"] == 0 and sc["minSize"] == 0:
                    skipped.append(arn)
                    continue
                _remember(table, {
                    "resource_type": EKS_NODEGROUP,
                    "resource_arn": arn,
                    "cluster_name": cluster,
                    "nodegroup_name": name,
                    "min_size": sc["minSize"],
                    "max_size": sc["maxSize"],
                    "desired_size": sc["desiredSize"],
                })
                # maxSize must stay >= 1, so it is left as it is.
                eks.update_nodegroup_config(
                    clusterName=cluster,
                    nodegroupName=name,
                    scalingConfig={"minSize": 0, "maxSize": sc["maxSize"], "desiredSize": 0},
                )
                done.append(arn)
            except ClientError as e:
                log.error("scaling down %s/%s: %s", cluster, name, e)
                failed.append(f"{cluster}/{name}")
    return _result("eks_scale_down", done, skipped, failed)


def eks_scale_up(event, context):
    eks, table = boto3.client("eks"), _table()
    done, failed = [], []
    for item in _records(table, EKS_NODEGROUP):
        arn = item["resource_arn"]
        try:
            eks.update_nodegroup_config(
                clusterName=item["cluster_name"],
                nodegroupName=item["nodegroup_name"],
                scalingConfig={
                    "minSize": int(item["min_size"]),
                    "maxSize": int(item["max_size"]),
                    "desiredSize": int(item["desired_size"]),
                },
            )
            _forget(table, item)
            done.append(arn)
        except ClientError as e:
            log.error("restoring %s: %s", arn, e)
            failed.append(arn)
    return _result("eks_scale_up", done, [], failed)
