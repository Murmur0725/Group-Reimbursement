#!/bin/bash
# 在阿里云 ECS 上放行 Web 端口（80/443）。
# 依赖：实例已绑定 RAM 角色，且角色允许 ecs:AuthorizeSecurityGroup 等权限。
#
# 用法：sudo bash scripts/open_ports.sh <RAM角色名>
set -euo pipefail

ROLE_NAME="${1:-}"
if [ -z "$ROLE_NAME" ]; then
  echo "用法: $0 <RAM角色名>" >&2
  echo "例如: $0 ecs-murmur-ops" >&2
  exit 1
fi

REGION="${REGION:-cn-shenzhen}"
INSTANCE_ID="${INSTANCE_ID:-i-wz9b2liylibo4ttrwbp7}"
PY="${PY:-/opt/group-reimbursement/.venv/bin/python}"
PORTS="${PORTS:-80 443}"

echo "==> 1/5 配置 EcsRamRole 模式（角色: $ROLE_NAME）"
aliyun configure set --mode EcsRamRole --ram-role-name "$ROLE_NAME" --region "$REGION" >/dev/null

echo "==> 2/5 验证凭证是否可用"
if ! aliyun sts GetCallerIdentity >/dev/null 2>&1; then
  echo "[失败] 拿不到临时凭证。请确认：" >&2
  echo "  - 实例已绑定 RAM 角色 $ROLE_NAME" >&2
  echo "  - 角色已授权 ECS 只读/安全组权限" >&2
  exit 1
fi
echo "凭证 OK"

echo "==> 3/5 查询实例所属安全组"
SG_JSON=$(aliyun ecs DescribeInstances --RegionId "$REGION" --InstanceIds "[\"$INSTANCE_ID\"]")
SG_IDS=$(printf '%s' "$SG_JSON" | "$PY" -c "
import json, sys
d = json.load(sys.stdin)
for inst in d['Instances']['Instance']:
    for sg in inst['SecurityGroupIds']['SecurityGroupId']:
        print(sg)
")
if [ -z "$SG_IDS" ]; then
  echo "[失败] 没查到安全组" >&2
  exit 1
fi
echo "安全组: $(echo $SG_IDS | tr '\n' ' ')"

echo "==> 4/5 放行端口"
for SG in $SG_IDS; do
  for PORT in $PORTS; do
    OUT=$(aliyun ecs AuthorizeSecurityGroup --RegionId "$REGION" \
      --SecurityGroupId "$SG" \
      --IpProtocol tcp \
      --PortRange "$PORT/$PORT" \
      --SourceCidrIp 0.0.0.0/0 \
      --Description "group-reimbursement-web" 2>&1 || true)
    if printf '%s' "$OUT" | grep -qi "already exists\|Duplicate"; then
      echo "  $SG tcp/$PORT 已存在，跳过"
    else
      echo "  $SG tcp/$PORT 已放行"
    fi
  done
done

echo "==> 5/5 回显当前入方向规则"
for SG in $SG_IDS; do
  aliyun ecs DescribeSecurityGroupAttribute --RegionId "$REGION" \
    --SecurityGroupId "$SG" 2>&1 | "$PY" -c "
import json, sys
d = json.load(sys.stdin)
print('安全组', d.get('SecurityGroupId'), d.get('SecurityGroupName'))
for p in d.get('Permissions', {}).get('Permission', []):
    if p.get('Direction') == 'ingress':
        print('  ingress', p.get('IpProtocol'), p.get('PortRange'),
              p.get('SourceCidrIp') or p.get('SourceGroupId'),
              p.get('Description', ''))
" || echo "  （解析失败，原始输出见上）"
done

echo "完成。"
