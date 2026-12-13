# 모델 release · B

학습된 모델(release 묶음)을 두는 곳이다. 통합에 필요해서 Git에 둔다(D0028, [데이터](../../../docs/design/data.md) §6). 여기 두는 것은 FL로 만든 **공통 base**뿐이다. 판매자별 개인화 사본과 개별 업데이트(FL delta)는 두지 않는다.

**이용 조건.** 이 폴더의 파일은 GitLab `main`과 함께 GitHub 공개 저장소로 복사돼 공개된다. `ic100-*` 네 묶음은 Instacart 2017(원 이용 조건 "as-is, 비상업적 사용"), `dhrd-se-g-fit76-s0`는 DHRD Stockholm(MIT)으로 학습한 공통 base 가중치이고, 비상업·연구용 학교 과제의 결과다. 모두 보호 FL이 아니라 비보호 FL 시뮬레이션이다. 가중치에는 원자료 행(고객·주문·상품 행)이 없다. Dunnhumby로 학습한 모델은 없다.

`ic100-*` 네 묶음은 Instacart 가상 판매자 100곳으로 돌린 **비보호 FL 시뮬레이션**(다음 장바구니, seed 0)의 마지막 라운드 공유 가중치다. 보호 FL 결과가 아니다(D0020). seed가 1개라서 탐색 결과다.

| 폴더 | variant | architecture_version | 라운드 |
| --- | --- | --- | --- |
| `ic100-T_lm-r500` | text_only | 1 | 500 |
| `ic100-R_lm-r500` | text_relation (서비스 기본) | 2 | 500 |
| `ic100-T_lm-r1000` | text_only | 1 | 1,000 |
| `ic100-R_lm-r1000` | text_relation | 2 | 1,000 |
| `dhrd-se-g-fit76-s0` | kiosk_cart (키오스크 모델 G, 서비스 기본) | 3 | 20 |

`dhrd-se-g-fit76-s0`는 DHRD Stockholm 매장 968곳의 0~75일 주문으로 돌린 비보호 FL 시뮬레이션(FedAvg 20라운드, seed 0)의 공유 가중치다. test 기간(76~89일)은 읽지 않았다. 원래 로컬 설치 전용으로 Git 밖에 두었으나(D0028 수정, 2026-12-12) 학교 시연 서버와 다른 팀원 PC에 같은 모델을 설치하려고 2026-12-13 B 사람 결정으로 여기에 넣었다. provenance.json의 `use`와 labels는 만들 때의 표시를 바이트 그대로 둔다.

- r500은 [결정 요약](../../../docs/design/decisions.md) D0024의 첫 release다.
- r1000은 같은 실행을 500라운드에서 이어 1,000라운드까지 학습한 것이다(provenance.json의 `continued_from`).
- 각 폴더에는 release.json, manifest.json, weights.npz, provenance.json이 있다. [release_bundle.py](../../evaluation/release_bundle.py)가 만든 파일을 바이트 그대로 옮겼다.
- provenance.json에 데이터, 실행 이름, 코드 커밋, seed, 라운드 수, 표시(`unprotected FL simulation` 등)가 있다.

## 파일 확인

모든 파일의 SHA256은 [SHA256SUMS.txt](SHA256SUMS.txt)에 있다. 이 폴더에서 `sha256sum -c SHA256SUMS.txt`로 확인한다.

| 폴더 | weights.npz SHA256 |
| --- | --- |
| `ic100-T_lm-r500` | `2b32dfb73833b097eb075e9f1c1d86a71007502111fe83cefa706434c4e42d94` |
| `ic100-R_lm-r500` | `9ceb2d16660070e17b1d6c984b379dbb1354b7f7782956b8c8de55a42d99f087` |
| `ic100-T_lm-r1000` | `7652451f220e1482bb44b3d46d95d1690dae6c2195fe34b4c2b74f474d24265d` |
| `ic100-R_lm-r1000` | `41a5e1b4cce046249fa3ace95a95fc60a85ef8bb9b1221b07188283d5a770a3b` |
| `dhrd-se-g-fit76-s0` | `20e20cf9ca6cd07f4cb52111a70c5024380d309028448e16b4893ea4d7816135` |

## 설치

판매자 `MODEL_DIR`에 고정 인코더를 먼저 넣고, 그다음 release를 넣는다. 저장소 루트에서 실행한다.

```text
python -m commerce.evaluation.encoder_probe --download --only minilm-l12 --cache-dir commerce/evaluation/cache/encoders
python -m commerce.packages.recommender.install --model-dir <MODEL_DIR> --encoder-dir commerce/evaluation/cache/encoders/sentence-transformers__paraphrase-multilingual-MiniLM-L12-v2/e8f8c211226b894fcb81acc59f3b34ba3efd5f42
python -m commerce.packages.recommender.install --model-dir <MODEL_DIR> --release-dir commerce/models/releases/ic100-R_lm-r1000 --variant text_relation
python -m commerce.packages.recommender.install --model-dir <MODEL_DIR> --release-dir commerce/models/releases/ic100-T_lm-r1000 --variant text_only
python -m commerce.packages.recommender.install --model-dir <MODEL_DIR> --release-dir commerce/models/releases/dhrd-se-g-fit76-s0 --variant kiosk_cart
```

- 첫 줄은 인코더(MiniLM-L12, 약 450 MiB)를 `commerce/evaluation/cache/encoders/`에 받는다. 이 폴더는 Git 제외다. 받은 뒤 작은 비교를 한 번 돌려 집계만 `commerce/evaluation/outputs/encoder_probe/`에 쓴다.
- 500라운드판을 쓰려면 `r1000`을 `r500`으로 바꾼다.
- 설치는 C의 coordinator에서 받은 release와 같은 검사를 거친다(`install.py` 머리말).

## 새 묶음을 더할 때

- 위 이용 조건에 맞는 것만 더한다. 공개 데이터(Instacart 2017, DHRD)로 FL 학습한 공통 base여야 한다. 다른 데이터로 학습한 모델이나 개인화 사본을 두려면 사람이 다시 정한다.
- 폴더 이름은 model_version과 같게 하고, 네 파일(release.json, manifest.json, weights.npz, provenance.json)을 함께 넣는다. provenance.json에는 출처(데이터, 실행, 코드 커밋)와 비보호 FL 시뮬레이션 표시가 있어야 한다.
- `python -m commerce.tools.gate policy`는 `<model_version>/` 바로 아래의 이 네 이름만 허용한다. 체크포인트(`*.pt`), 평가 표(`*.csv`), 하위 폴더에 둔 모델·데이터 파일, 5 MB를 넘는 파일은 실패한다. MR 파이프라인은 MR 범위에서 더했다가 지운 파일도 잡는다(이력에 남기 때문이다).
- [SHA256SUMS.txt](SHA256SUMS.txt)와 이 README의 표를 같은 MR에서 고친다.
