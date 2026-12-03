"""
按明文 IP 管理注册限制（正式能力，不是临时接口，线上也保留）。

用法（在 conda 环境里执行，注意用绝对路径 python）：
  # 查看某 IP 当前状态（不存在则只显示，不创建）
  python manage.py ip_policy 203.0.113.7 --show

  # 放行某 IP（不受 5 个上限约束）
  python manage.py ip_policy 203.0.113.7 --whitelist on

  # 取消放行
  python manage.py ip_policy 203.0.113.7 --whitelist off

  # 给某 IP 单独设上限（覆盖全局 5；0 表示完全禁止）
  python manage.py ip_policy 203.0.113.7 --limit 10

  # 改回「跟随全局配置」
  python manage.py ip_policy 203.0.113.7 --limit none

  # 重置该 IP 已用次数（等于重新给满注册机会）
  python manage.py ip_policy 203.0.113.7 --reset

  # 加备注
  python manage.py ip_policy 203.0.113.7 --note "评委演示机"

IP 明文只在本命令的参数里出现，不会被写进数据库；库里始终只有哈希 + 脱敏串。
"""
from django.core.management.base import BaseCommand, CommandError

from core.identity import ip_hash, mask_ip, normalize_ip
from core.models import IpRecord, QuotaConfig


class Command(BaseCommand):
    help = "按明文 IP 查看/放行/改上限/重置注册机会（数据落在 fyp_ip_record）"

    def add_arguments(self, parser):
        parser.add_argument("ip", type=str, help="明文 IP（仅用于计算哈希，不入库）")
        parser.add_argument("--show", action="store_true", help="只显示，不修改")
        parser.add_argument("--whitelist", choices=["on", "off"], help="放行 / 取消放行")
        parser.add_argument("--limit", type=str, help="单独上限；填 none 表示跟随全局配置")
        parser.add_argument("--reset", action="store_true", help="把该 IP 已用身份数清零")
        parser.add_argument("--note", type=str, help="备注")

    def handle(self, *args, **opts):
        ip = normalize_ip(opts["ip"])
        h = ip_hash(ip)
        cfg = QuotaConfig.get_solo()

        if opts["show"]:
            rec = IpRecord.objects.filter(ip_hash=h).first()
            if rec is None:
                self.stdout.write("未找到该 IP 的记录（尚未创建过身份）。")
                self.stdout.write("全局上限 = %s；本地 dev 回环地址默认放行。" % cfg.ip_max_identities)
                return
            self._print(rec, cfg)
            return

        rec, created = IpRecord.objects.get_or_create(
            ip_hash=h, defaults={"ip_masked": mask_ip(ip)})
        changed = []

        if opts["whitelist"] == "on":
            rec.is_whitelisted = True
            changed.append("放行=开")
        elif opts["whitelist"] == "off":
            rec.is_whitelisted = False
            changed.append("放行=关")

        if opts["limit"] is not None:
            v = opts["limit"].strip().lower()
            if v == "none":
                rec.custom_max_identities = None
                changed.append("单独上限=跟随全局")
            else:
                try:
                    n = int(v)
                    if n < 0:
                        raise ValueError
                    rec.custom_max_identities = n
                    changed.append("单独上限=%s" % n)
                except ValueError:
                    raise CommandError("--limit 必须是非负整数或 none")

        if opts["reset"]:
            rec.identity_count = 0
            changed.append("已用身份数清零")

        if opts["note"] is not None:
            rec.note = opts["note"][:200]
            changed.append("备注已更新")

        if changed:
            rec.save()
        self.stdout.write(self.style.SUCCESS(
            "%s 记录已处理：%s" % (mask_ip(ip), "、".join(changed) if changed else "无改动")))
        self._print(rec, cfg)

    def _print(self, rec, cfg):
        limit = rec.custom_max_identities if rec.custom_max_identities is not None else cfg.ip_max_identities
        self.stdout.write("  IP(脱敏)   : %s" % rec.ip_masked)
        self.stdout.write("  放行       : %s" % ("是（不受上限约束）" if rec.is_whitelisted else "否"))
        self.stdout.write("  生效上限   : %s (全局 %s)" % (limit, cfg.ip_max_identities))
        self.stdout.write("  已创建身份 : %s" % rec.identity_count)
        self.stdout.write("  关联身份数 : %s" % rec.visitors.count())
        self.stdout.write("  备注       : %s" % (rec.note or "-"))
