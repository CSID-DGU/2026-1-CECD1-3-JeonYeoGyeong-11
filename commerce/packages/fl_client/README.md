# 판매자 FL client · C

진입점: `lifecycle.create_client(runtime, jobs, config)`.
A가 제공한 B runtime과 동일한 jobs 객체를 사용한다. `await start()` / `await stop()`은 앱 lifespan에서 호출한다.
현재 기본 enabled=false로 네트워크/학습을 하지 않는다. 두 모드 모두 coordinator URL·토큰이 있어야 시작한다. 평문은 합성 입력 확인 파일이 있어야 하고([결정](../../../docs/design/decisions.md) D0025), 보호는 확인 파일 또는 `real_data=True`(판매자 자기 원장, D0030)를 받는다. 런타임이 `has_training_examples`로 학습 예제가 없다고 알려 주면 라운드를 묻지 않는다(OQ20 A안). 판매자 앱의 환경변수 경로에는 확인 파일이 없어 계속 거부된다. protected에도 확인 파일을 요구하는 것은 임시다: 실데이터 보호 라운드는 G4의 마지막 단계라 그 앞 검사가 끝날 때까지 켜지 않는다. 이 설정은 `commerce/deploy/fl_demo.py`만 만든다(policy 게이트).
작업 순서는 [C 카드](../../../docs/team/tasks/C.md)를 따른다. B 호출은 주입된 jobs에서 실행하고, 실데이터 유래 평문 제출을 허용하지 않는다. 보호 프로토콜 선정과 메시지 계약은 별도 작업이다.

합성 라운드의 판매자 쪽 구성 요소다. `start()`가 synthetic_plaintext에서 폴링 루프(`tick`)로 쓴다: 더 새 release를 먼저 설치하고, 이 판매자의 열린 라운드에 한 번만 참여한다.

- `install_only`: cohort 밖 판매자(신규 판매자 등)용 설치 전용 모드다. 확인 파일 없이 시작하며, 최신 release를 받아 설치만 하고 라운드에는 참여하지 않는다. 학습도 제출도 하지 않는다.
- `close_snapshot`·`state_dir`(D0029, 기본 꺼짐): 마감(`stop`) 때 학습할 스냅숏의 `local_data_ref`만 `state_dir/closing.json`에 적는다. 오픈(`start`) 뒤에는 이 파일이 있을 때만 `/rounds/current`를 불러 출석하고, 저장한 스냅숏으로 학습한다. 라운드가 합으로 끝나면 파일을 지우고, 폐기되면 남겨 다음 라운드에 다시 낸다. 켜는 것은 판매자 앱 설정(A)이다.
- 라운드 키 파일(D0034): `state_dir`가 있으면 보호 라운드의 X25519 개인키를 키를 보내기 전에 `state_dir/protected_key.json`에 둔다. 마스크한 바이트(`protected_submission.v1`과 payload)는 보내기 전에 같은 파일에 쓰고, 같은 쓰기에서 개인키를 지운다. coordinator가 받으면 "보냄" 표시만 남기고, 그 라운드가 더 이상 현재 라운드가 아니면 파일을 지운다. 앱이 마스크하기 전에 다시 켜지면 같은 키를 다시 보내고(coordinator는 같은 키를 받는다) 이어서 학습·제출한다. 마스크한 뒤에 다시 켜지거나 업로드가 일시 오류로 끊기면 저장한 바이트만 다시 보내고 다시 학습하지 않는다. 같은 키로 다른 업데이트를 두 번 마스크하면 coordinator가 두 업데이트의 차이를 알게 되기 때문이다(!97 검토). 파일은 판매자 호스트 밖으로 나가지 않고 한 번에 한 라운드만 담는다. POSIX에서는 처음부터 소유자만 읽게(0600) 만들고, Windows에서는 폴더 권한을 따르므로 `state_dir`를 매장 사용자 프로필 아래에 둔다. `state_dir`가 없으면 키와 마스크 바이트는 메모리에만 있다(`rounds.RoundKeyMemory`).
- `poll_seconds`(기본 2초): `tick` 사이 간격이다. 켜져 있는 동안 매번 `/models/latest`를 묻고, 보낼 데이터가 있으면 `/rounds/current`도 묻는다. coordinator의 자동 cohort는 최근 10초(`presence_seconds`) 안에 질의한 매장만 출석으로 보므로, 이 방식에서는 간격을 그보다 여러 배 짧게 둔다. 2초는 그 조건에 맞춘 시연값이다. 영업용으로 분 단위(예: 60초)로 늘리는 것은 모집 시간 안에 한 번 온 매장을 출석으로 보는 cohort(D0034 제안)와 함께 하고, 재요청 간격 T(D0035, 영업용 1시간)보다 충분히 짧게 둔다.
- `attestation`: 합성 입력 확인 파일(`c.synthetic_attestation.v1`). 학습 직전 B runtime의 `snapshot_digest(local_data_ref)`가 파일의 내용 해시와 다르거나 runtime에 그 메서드가 없으면 `SyntheticInputRefused`로 아무것도 제출하지 않는다. `source` 필드는 보지 않는다.

- `submission.build_submission`: B의 `TrainingResult.shared_delta`만으로 round_submission과 npz를 만든다.
  - tensor 집합·float32·유한값·지표(유한한 비음수 또는 null)를 확인한다.
  - 서빙 모델·개인화 tail·`export_shared_state`는 읽지 않는다.
- `submission.verify_release`: model_release·manifest 해시·weights 크기와 SHA-256·tensor 집합을 확인한다. 확인을 통과해야 `install_release`에 넘긴다.
- `transport.CoordinatorTransport`: coordinator 경로를 Bearer 토큰으로 부른다.
  - weights 수신에 8 MiB 한도를 적용한다.
  - 제출의 Location이 정해진 경로가 아니면 따라가지 않는다.
- `rounds.participate`: 열린 라운드가 이 판매자의 것일 때만 학습한다.
  - round_config의 manifest·architecture가 B의 manifest와 다르면 학습하지 않는다.
  - 설정한 variant를 B 호출에 그대로 넘긴다.
- `rounds.install_latest`: latest → manifest·weights 검증 → B `install_release`. 라운드 참가 이력이 없는 신규 판매자도 같다.
- `secure_mask.MaskingSession`: D0026 보호 라운드의 판매자 쪽.
- `rounds.participate_protected`: 보호 라운드 한 번. 라운드 모델과 입력을 확인한 뒤 새 키를 보내고, 학습한 뒤 peers를 기다려 마스크 벡터를 낸다. 학습을 끝내지 못하면 아무것도 내지 않고 라운드는 deadline에 폐기된다. `FLClient`는 `mode="protected"`일 때 이 함수로 참여한다. 일시 오류(네트워크·작업 슬롯)가 나면 키를 보낸 뒤라도 다음 폴링에 같은 라운드를 다시 시도한다(D0035). 키와 그 뒤의 마스크 바이트는 라운드 키 저장소(`state_dir`가 있으면 파일, 없으면 `rounds.RoundKeyMemory`)에 남아 있으므로 같은 키나 처음 마스크한 바이트를 그대로 다시 보낸다. 마스크한 뒤에는 다시 학습하지 않는다. 마스크 단계에서 빠진 매장 때문에 새 round_id로 다시 연 라운드에서는 그 라운드의 seed로 새로 학습하고, 앞 라운드의 업데이트는 다시 쓰지 않는다(!96 검토). 일시 오류가 아닌 실패와 학습을 끝내지 못한 라운드는 같은 프로세스에서 다시 시도하지 않는다. `cryptography`는 이 함수 안에서만 불러오므로 FL을 끈 판매자 앱은 없어도 시작한다.
  - 라운드마다 새 X25519 키를 만들고, 상대마다 HKDF-SHA256으로 키를 유도해 ChaCha20 키스트림을 마스크로 쓴다(`cryptography`).
  - delta를 manifest 순서로 펼쳐 `[-clip, clip]`·소수 20비트로 양자화하고, 지표 4칸(loss·grad norm의 합과 유효 수, 64·소수 10비트)을 붙인다.
  - peers 목록에서 자기 공개키가 바뀌었으면 `FORBIDDEN`으로 제출하지 않는다. 마스크를 만든 뒤 비밀키를 버리고, 재시도에는 같은 바이트를 돌려준다.
  - 양자화 함수(`encode`, `decode_sum`, `check_no_wrap`)는 coordinator도 같은 것을 쓴다.
