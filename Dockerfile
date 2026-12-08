# 本地多账号邮件工作台（修订版）—— 纯 Python 标准库，无第三方运行时依赖。
FROM python:3.12-slim

WORKDIR /app
COPY data ./data
COPY server ./server
COPY site ./site
# records/ 由容器内运行时创建，用于持久化已读与副本状态。
RUN mkdir -p records

EXPOSE 8000
# 监听 0.0.0.0 以便端口映射；延迟与账号配置见 data/lab.json。
CMD ["python3", "server/lab.py", "--host", "0.0.0.0", "--port", "8000"]
