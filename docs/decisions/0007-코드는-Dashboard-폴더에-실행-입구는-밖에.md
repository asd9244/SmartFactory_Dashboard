# 0007. 프로그램 코드는 Dashboard 폴더에, 문서와 실행 입구는 밖에 둔다 (2026-12-05)
- 상황: 저장소 맨 위에 코드 폴더와 설정 파일이 20개 넘게 섞여 있어서 복잡해 보였다. 사용자가 프로젝트를 Dashboard 폴더 하나로 정리하고, 밖에 있어도 되는 파일은 밖에 두기로 했다.
- 후보: A. 코드는 Dashboard 안에, docker-compose.yml과 .env.example은 밖에 / B. docker-compose.yml까지 전부 Dashboard 안에 (실행할 때 `cd Dashboard` 후 `docker compose up`)
- 고른 것: A (Claude 제안, 사용자 확인)
  - 밖: CLAUDE.md, LICENSE, 용어집.md, docs/, docker-compose.yml, .env.example, .gitignore, .gitattributes
  - Dashboard 안: simulator, collector, backend, frontend, config, db, broker, docker, scripts, pyproject.toml, uv.lock, .dockerignore
- 이유: 받은 사람이 폴더에 들어가지 않고 맨 위에서 docker compose up 한 번으로 띄울 수 있게 하기 위해서.
- 감수한 것: Python 테스트와 처리량 시험은 Dashboard 폴더에 들어가서 실행한다. docker-compose.yml 안의 경로가 모두 `./Dashboard/...`로 길어졌다.
