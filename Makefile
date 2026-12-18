.PHONY: deploy seed logs down reset dev loadtest test e2e

deploy:      ## 第一次：一键部署全部服务（pg + minio + app）
	docker compose up -d --build --wait

seed:        ## 第二次：灌入工作流与知识库（幂等，更新工作流也走这里）
	docker compose --profile seed run --rm --build seeder

logs:
	docker compose logs -f app

down:
	docker compose down

reset:       ## 危险：清空全部数据（含数据库和对象存储）
	docker compose down -v

dev:         ## 本地裸跑（不走 docker，需自备 PG/MinIO 并配置 .env）
	uvicorn app.main:app --reload --port 8000

loadtest:    ## 并发流式压测（首 token 延迟 / 总耗时 P50 P95）
	python scripts/load_test.py

test:        ## 离线单元测试（不依赖数据库/LLM/对象存储）
	python tests/unit/run_all.py

e2e:         ## 测试台批量回归（需服务已启动；输出 tests/e2e/runs/report.jsonl）
	python tests/e2e/runner.py