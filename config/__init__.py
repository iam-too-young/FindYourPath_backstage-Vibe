"""PyMySQL 适配层：把自己注册成 MySQLdb，供 django.db.backends.mysql 使用。

必须放在 config 包的 __init__.py 里 —— Django 在导入 config.settings 之前会先导入
config 包，这样数据库后端加载时就能找到 MySQLdb。纯 Python、免编译，Windows / Ubuntu 通用。
"""
import pymysql

pymysql.install_as_MySQLdb()
