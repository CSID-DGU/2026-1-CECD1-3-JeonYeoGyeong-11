# 보호 집계 선정 기록

갱신: 2026-10-12 · 소유: C · 실행 기준 [D0017·D0021](decisions.md)
상태: 조사·측정 기록이다. 채택 결론은 [결정 요약](decisions.md) D0026이다(2026-10-10). 아래 수치는 단일 프로세스 프로토타입의 측정이고 보호 검증(G4)의 증거가 아니다.

## 1. 요구와 범위

요구는 [D0021](decisions.md), [인터페이스](interfaces.md) §6~7, [아키텍처](architecture.md) §3에 있다. 이 문서는 되풀이하지 않고 선택에 영향을 준 것만 쓴다.

- 이탈 허용 0. 한 명이라도 빠지면 라운드를 폐기하므로 마스크 복구(비밀 분산)가 필요 없다.
- 새 암호 구성·자체 난수 생성기·자체 키 교환은 금지. 표준 라이브러리의 키 교환·키 유도·스트림 암호로 공개 프로토콜을 구현하는 것은 허용.
- 위협은 정상 프로토콜을 따르며 개별 정보에 관심을 갖는 중앙(honest-but-curious)이다. 악성 서버는 범위 밖이다.
- 환경은 Python 3.11, numpy 2.4.6, fastapi 0.141.1, uvicorn 0.53.0([lock](../../commerce/requirements-lock.txt)). 합성 평문 coordinator는 이미 FastAPI 위에 있다.

## 2. 후보 비교

| 후보 | 판정 | 근거 |
| --- | --- | --- |
| A. Flower `SecAggPlusWorkflow` (flwr 1.39.0) | 라이브러리로는 제외, 프로토콜 참조로만 | 아래 §2.1 |
| B. 공개 프로토콜(pairwise masking)을 pyca/cryptography로 조립 | **채택(D0026)** | §2.2, §3 |
| C. TensorFlow Federated `SecureSumFactory` | 제외 | TF 생태계 연산자다. 이 프로젝트의 모델 경로는 PyTorch다. 단독 사용 가능 여부는 확인하지 않았다 |
| D. 동형암호 계열(예: NVIDIA FLARE의 HE 필터) | 이번에 검토하지 않음 | 마스킹 계열과 다른 방식이며 의존성과 암호문 크기가 크다. 비용을 측정하지 않았다 |
| E. 원 논문 전체(Bonawitz 2017: 이중 마스크·비밀 분산·서명) | 범위 밖 | 이탈 복구용 구성이다. D0021이 첫 범위에서 제외했다 |

### 2.1 Flower를 제외한 이유(확인한 것)

`pip install --dry-run flwr==1.39.0`을 프로젝트 venv에 대해 해석했다(설치하지 않음).

- `fastapi>=0.138.0,<0.139.0`, `uvicorn[standard]>=0.49.0,<0.50.0`, `starlette>=1.3.1,<1.4.0`을 요구한다. lock의 fastapi 0.141.1, uvicorn 0.53.0과 충돌하며 해석 결과는 둘을 내린다.
- 설치 대상이 30여 개 늘어난다(grpcio, protobuf, SQLAlchemy, alembic, uv, typer, rich 등).
- `cryptography>=46.0.7,<47.0.0`으로 상한을 둔다.
- SecAgg+ 워크플로는 Flower의 `ServerApp`/`ClientApp`과 SuperLink/SuperNode 전송 위에서 동작한다. 우리 coordinator는 자체 HTTP 경로와 Bearer 인증을 쓰므로 전송이 이중이 된다.
- Flower의 SecAgg는 이탈 복구를 위한 비밀 분산을 포함한다. 이탈 허용 0인 우리에게는 쓰지 않는 복잡도다.

따라서 의존성으로 들이지 않고, 메시지 구성과 상수를 읽는 참조 구현으로만 쓴다. 위협 모델(semi-honest)은 [Flower 논문](https://arxiv.org/abs/2205.06117)에 있다. 본 조사에서 그 문서의 세부(라운드 수 등)는 직접 확인하지 않았다.

### 2.2 pyca/cryptography로 조립하는 방식의 의존성

- `cryptography==50.0.2`는 추가로 `cffi`, `pycparser`만 끌어온다(dry-run으로 확인).
- Windows(`cp311-abi3-win_amd64`)와 Linux(`cp311-abi3-manylinux_2_28_x86_64`) wheel이 모두 있다. Linux CI에서 실제 설치·게이트 통과는 아직 확인하지 않았다.
- 필요한 기능은 `X25519`, `HKDF`, `ChaCha20`이며 import가 된다는 것을 확인했다.
- lock에 추가하는 것은 의존성 변경이므로 C가 환경 호환성을 확인하는 별도 PR로 한다([개발 안내](../development.md)).

## 3. 채택안: 이탈 복구 없는 pairwise masking

[Bonawitz 2017](https://eprint.iacr.org/2017/281.pdf)의 핵심인 쌍별 마스크만 쓰고, 이탈 복구에 쓰는 부분을 뺀다.

**라운드 흐름**

1. coordinator가 round_id, model_version, 고정 cohort(N명)를 안내한다.
2. 각 판매자가 그 라운드 전용 X25519 임시 키를 만들고 공개키를 coordinator에 보낸다. coordinator는 N명이 모이면 전체 공개키 목록을 돌려준다.
3. 판매자 i는 각 상대 j와 ECDH로 공유 비밀을 얻고 `HKDF-SHA256(salt=round_id, info=model_version|id_a|id_b)`로 키를 유도한다. 그 키로 ChaCha20 키스트림을 만들어 마스크 m_ij로 쓴다.
4. 판매자는 clip·양자화한 delta에 `+m_ij`(i<j) 또는 `-m_ij`(i>j)를 Z_2^32에서 더해 제출한다.
5. coordinator는 제출자가 cohort 전원인지 먼저 확인한다. 전원이면 합을 구해 평균을 공개하고 아니면 합을 계산하지 않고 라운드를 폐기한다.

**원 논문에서 뺀 것과 이유**

| 뺀 것 | 이유 | 이로 인한 한계 |
| --- | --- | --- |
| 비밀 분산(Shamir)·이탈 복구 | 이탈 허용 0(D0021) | 이탈하면 라운드 전체를 새 키로 다시 시작한다 |
| 개인 마스크(이중 마스킹) | 이중 마스킹은 "이탈했다고 주장된 사용자"의 쌍별 비밀을 서버가 복구할 수 있을 때를 막는다. 비밀 분산이 없으면 서버가 쌍별 비밀을 얻을 방법이 없다 | 아래 §6의 열린 항목 1 |
| 공개키 서명·합의 검사 | 악성 서버를 범위 밖으로 둠 | 키를 바꿔치는 중앙에는 보호되지 않는다(§6) |

세부 규칙은 다음과 같다.

- 키는 라운드마다 새로 만들고 라운드가 끝나면 폐기한다. 같은 쌍의 마스크를 다른 라운드에 재사용하지 않는다.
- 같은 라운드에서 같은 바이트의 재시도는 같은 결과를 돌려준다. 폐기된 라운드는 재개하지 않고 새 round_id와 새 키로 처음부터 한다([인터페이스](interfaces.md) §6과 같은 규칙).
- 같은 cohort에 대해 작은 부분집합의 합을 반복해서 공개하지 않는다. 부분집합 합은 만들지 않는다.
- 로컬 지표(`loss_mean` 등)와 유효 여부는 delta 벡터 뒤에 원소로 붙여 같은 방식으로 합산한다. 개별 값은 중앙에 보이지 않는다([인터페이스](interfaces.md) §7).

핵심 마스크 함수의 모양은 다음과 같다. 정확한 구현은 프로토콜 schema·fixture 뒤에 정한다.

```python
def mask(self, vec, peers, round_id, model_version):
    out = quantize(vec).astype(np.uint64)           # clip 후 고정소수점, Z_2^32
    for pid, peer_pub in peers.items():
        if pid == self.cid:
            continue
        key = self._pair_key(peer_pub, pid, round_id, model_version)  # X25519 -> HKDF
        m = chacha20_stream(key, vec.size).astype(np.uint64)           # 키스트림
        out = out + m if self.cid < pid else out + 2**32 - m
    return (out % 2**32).astype(np.uint32)
```

## 4. 프로토타입 측정

격리된 venv(Python 3.11.4, cryptography 50.0.2, numpy 2.4.6)에서 단일 프로세스로 실행했다. 프로젝트 코드가 아니며 저장소에 넣지 않았다. 네트워크·직렬화·인증 비용은 포함하지 않는다.

| 항목 | 결과 |
| --- | --- |
| N=5, 10만 원소, 평균 최대 오차 | 4.47e-7 (양자화 한계 0.5/2^20 = 4.77e-7 이내) |
| N=5에서 한 명 제외한 합 | 최대 오차 512. 값이 의미 없이 어긋나므로 합을 공개하면 안 된다 |
| 마스크된 벡터 vs 평문의 상관 | -0.002, 같은 값이 나온 비율 0 |
| 상위 4비트 분포 χ²/자유도 | 1.45. 균등과 어긋난다고 볼 근거는 없다. **균등함의 증명은 아니다** |
| 같은 입력, 다른 round_id | 마스크된 값이 같은 원소 0 |
| 판매자 1명의 마스크 계산 시간 | N=5·50만 원소 0.03 s, N=5·200만 원소 0.16 s, N=10·200만 원소 0.36 s |

- 한 명이 빠졌을 때 합이 틀리다는 것은 **합 자체로는 알 수 없다.** 따라서 제출자 수가 cohort와 같은지를 합산 전에 coordinator가 확인해야 한다(§3의 5단계).
- 비용은 판매자당 상대 수(N-1)에 비례한다.

## 5. 양자화와 크기

- 연산 공간은 Z_2^32다. 값은 `[-clip, clip]`으로 자른 뒤 `2^20`을 곱해 반올림한다.
- N명의 부호 있는 합이 int32를 넘으면 조용히 감긴다. 조건은 `N × clip × 2^20 < 2^31`이다. clip=4.0이면 N<512이고, 프로토타입은 이 조건을 넘는 N을 거부했다.
- 평균의 원소별 오차는 최대 `0.5/2^20`(약 4.8e-7)이다. clip을 넘는 값은 잘려 편향이 생기며, 이 오차는 별도다.
- **실제 delta 측정 (2026-10-07):**
  - 조건: B의 R_lm 서비스 모델(MiniLM, 공유 원소 284,800개), B의 g3 시나리오 cohort 3곳, random init base에서 FedAvg 2라운드. 학습 설정은 `local_steps=20`, `lr=1e-3`, AdamW(weight_decay 0.01), batch 16, 음성 20.
  - 결과: |delta| 최대는 0.0136(1라운드)과 0.0133(2라운드)이다. 99.9% 분위는 0.012·0.011, 중앙값은 0.0038·0.0021이다. base 가중치 최대는 4.22다.
  - 해석: AdamW는 한 step에 약 lr만큼 움직이므로 |delta|는 대략 `local_steps × lr × (1 + weight_decay × max|w|)` ≈ 0.021 안에 묶인다. 측정값이 이 상한 안이다.

  | clip | 소수 비트 | 잘린 원소 | 평균 최대 오차 | 상대 L2 오차 | 감기지 않는 최대 인원 |
  | --- | --- | --- | --- | --- | --- |
  | 0.01 | 20 | 1.05% / 0.26% | 1.7e-3 / 1.1e-3 | 1.5e-2 / 1.1e-2 | 204,799 |
  | 0.05 | 20 | 0 | 4.8e-7 | 4.0e-5 / 7.7e-5 | 40,959 |
  | **0.1** | **20** | **0** | **4.8e-7** | **4.0e-5 / 7.7e-5** | **20,479** |
  | 1.0 | 20 | 0 | 4.8e-7 | 4.0e-5 / 7.7e-5 | 2,047 |
  | 0.1 | 16 | 0 | 7.6e-6 | 6.5e-4 / 1.2e-3 | 327,679 |

  (두 값은 1라운드 / 2라운드. 오차는 양자화한 합의 평균과 float 평균의 차이다.)
- **제안 (사람 결정 항목에 더함):**
  - 소수 비트는 20.
  - clip은 고정값이 아니라 라운드 설정에서 정한다: `clip = 2 × local_steps × learning_rate`. 모델 시작값(`local_steps=40`, `lr=1e-3`)이면 0.08이고, 이번 측정 설정이면 0.04다. 측정한 최대값의 약 3배이며, 감기지 않는 최대 인원도 수만 명이다.
  - coordinator가 이 값을 보호 라운드 메시지에 넣고, 판매자는 그 값으로 자른다. 학습 설정을 바꾸면 clip도 따라 바뀐다.
- 측정의 한계: random init base와 작은 합성 시나리오의 두 라운드다. 학습된 release, 큰 판매자, 다른 optimizer 설정에서는 다시 잰다. 측정 스크립트는 저장소 밖에 두었다.
- **재측정 (2026-10-12, D0026의 G4 전 확인):**
  - 조건: base는 실제 MiniLM R_lm 모델로 FedAvg 10라운드를 돈 release(fl_demo 2026-10-07, 가중치 최대 4.22)다. 판매자는 g3 cohort 3곳(구매 210건씩)과 같은 생성기로 만든 큰 합성 판매자 1곳(고객 300명 × 방문 12회, 구매 3,600건)이다. B가 잰 Instacart 판매자 한 곳(구매 1,856건, #54)보다 크다. 설정은 fl_demo 실제 모델 설정(`local_steps=20`, `max_local_epochs=2`, batch 16, 음성 20)과 [모델 경계](model.md) §6 시작값(`local_steps=40`, `max_local_epochs=6`, batch 64, 음성 200), 둘 다 `lr=1e-3`이다. 판매자마다 설정마다 `train_round` 한 번이며 `round_id="clip-probe"`, `seed=0`이다. 큰 판매자는 `scenario._seller(..., customers=300, visits=12, seed=77, with_new_item=True)`다. 재는 명령은 `python -m commerce.deploy.clip_probe <encoder_dir> <registry_dir 또는 release_dir> [variant]`이고 |delta| 통계만 출력한다.

  | 설정 | clip | 판매자 | \|delta\| 최대 | 99.9% 분위 | 잘린 원소 | 최대 / clip |
  | --- | --- | --- | --- | --- | --- | --- |
  | fl_demo | 0.04 | g3 cohort 3곳 | 0.0126~0.0130 | 0.011 | 0 | 0.33 |
  | fl_demo | 0.04 | 큰 판매자 | 0.0173 | 0.0145 | 0 | 0.43 |
  | model.md §6 | 0.08 | g3 cohort 3곳 | 0.0111~0.0117 | 0.010 | 0 | 0.15 |
  | model.md §6 | 0.08 | 큰 판매자 | 0.0263 | 0.0195 | 0 | 0.33 |

  - 결론: 8건 모두 clip에 잘린 원소가 없고, 가장 큰 값도 clip의 43%다. `clip = 2 × local_steps × learning_rate`를 유지한다. 작은 판매자는 epoch 상한 때문에 step이 덜 돌아 §6 설정에서도 delta가 작다.
  - B의 실험실 release로 다시 잰 결과(같은 날): base는 `ic100-R_lm-r500`(text_relation)과 `ic100-T_lm-r500`(text_only)이다. 둘 다 Instacart 판매자 100곳의 비보호 FL 500라운드이고 가중치 최대는 3.93·3.99다. 판매자와 설정은 위와 같다.

  | release | 설정 | clip | g3 cohort 3곳 최대 | 큰 판매자 최대 | 잘린 원소 | 최대 / clip |
  | --- | --- | --- | --- | --- | --- | --- |
  | R_lm | fl_demo | 0.04 | 0.0130~0.0138 | 0.0168 | 0 | 0.42 |
  | R_lm | model.md §6 | 0.08 | 0.0115~0.0116 | 0.0267 | 0 | 0.33 |
  | T_lm | fl_demo | 0.04 | 0.0133~0.0137 | 0.0169 | 0 | 0.42 |
  | T_lm | model.md §6 | 0.08 | 0.0115~0.0119 | 0.0290 | 0 | 0.36 |

  - 결론: 두 base와 두 variant의 24건 모두 잘린 원소가 없다. AdamW는 한 step에 원소마다 대략 `lr`만큼만 움직이므로 delta 크기는 데이터보다 step 수와 lr이 정한다. 라운드마다 새 AdamW라 한 원소는 20 step에 최대 약 1.06 × `local_steps × lr`, 40 step에 약 1.19배까지 갈 수 있고(B가 실제 AdamW로 재현), clip(2배)에 닿는 것은 약 169 step이다. 그래서 실제 Instacart 판매자 측정은 이 확인에 필요하지 않다고 본다. `local_steps`가 150을 넘거나 AdamW의 beta·optimizer가 바뀌면 다시 확인한다.
  - 한계: 판매자는 모두 합성이다. clip을 넘는 값은 잘려 평균이 조금 치우칠 뿐 개별 값이 드러나지는 않으며, 합의 감김은 coordinator가 라운드를 열 때 막는다. 스크립트는 `commerce/deploy/clip_probe.py`다. 첫 표의 base는 fl_demo가 g3 cohort 3곳의 합성 데이터로 학습한 것이라 같은 base를 쓰려면 그 실행의 registry가 필요하다. B가 같은 release로 따로 잰 큰 판매자 최대값(0.017)은 표의 0.0168과 같다.
- **모델 G 재측정 (2026-12-13, #65):** base는 `dhrd-se-g-fit76-s0`(kiosk_cart, D0038·D0039)다. DHRD Stockholm 0~75일의 비보호 FL 시뮬레이션 20라운드이고(D0020) 가중치 최대는 4.10이다. 판매자·설정·명령은 2026-10-12 재측정과 같고 variant만 `kiosk_cart`다. G는 전체 softmax로 학습해 설정의 음성 수를 쓰지 않는다([모델 경계](model.md) §9). 원소는 222,099개다.

  | 설정 | clip | 판매자 | \|delta\| 최대 | 99.9% 분위 | 잘린 원소 | 최대 / clip |
  | --- | --- | --- | --- | --- | --- | --- |
  | fl_demo | 0.04 | g3 cohort 3곳 | 0.0186~0.0194 | 0.0163~0.0186 | 0 | 0.48 |
  | fl_demo | 0.04 | 큰 판매자 | 0.0185 | 0.0170 | 0 | 0.46 |
  | model.md §6 | 0.08 | g3 cohort 3곳 | 0.0178~0.0182 | 0.0169~0.0177 | 0 | 0.23 |
  | model.md §6 | 0.08 | 큰 판매자 | 0.0398 | 0.0359 | 0 | 0.50 |

  - 결론: 8건 모두 잘린 원소가 없어 `clip = 2 × local_steps × learning_rate`를 유지한다. 가장 큰 값은 clip의 50%로, 앞선 base들(최대 43%)보다 여유가 조금 작다.
  - 한계: 판매자는 모두 합성이고 seed는 하나다. 실제 매장 데이터로는 재지 않았다.
- uint32는 float32와 같은 4바이트다. 전송 한도 8 MiB([인터페이스](interfaces.md) §5)는 마스크 전에도 후에도 같다. 헤더를 제외하면 약 209만 원소가 상한이다.

## 6. 한계와 결정

**이 방식이 보장하지 않는 것(결과에 적는다)**

- 판매자 N-1명이 공모하면 나머지 한 명의 업데이트를 계산할 수 있다. 최소 인원 5명은 이를 없애지 않는다(D0021).
- 공개키를 중계하는 coordinator가 키를 바꿔치면 개별 업데이트를 복구할 수 있다. 키 서명이 없으므로 악성·침해된 중앙은 범위 밖이다. 서명하려면 판매자 키의 신뢰 경로가 필요하며 OQ14와 같은 문제를 만난다.
- 악의적인 판매자가 범위를 벗어나는 큰 값을 넣어도 마스크 때문에 중앙이 검사할 수 없다. clip은 판매자 쪽에서만 적용된다.
- 집계된 모델에서의 추론, 참여 여부 같은 운영 메타데이터는 보호하지 않는다([아키텍처](architecture.md) §2~3).
- 한 PC 시연은 호스트 관리자에 대한 격리를 증명하지 않는다.

**결정 (D0026, 2026-10-10)**

조사 때 사람에게 올린 네 항목은 아래처럼 정했다. 세부 문구는 D0026이 기준이다.

1. 이중 마스킹을 뺀 pairwise masking은 D0021의 허용 범위다. 근거는 §3 표(비밀 분산이 없어 서버가 쌍별 비밀을 얻을 길이 없음)이며, 이 논증은 외부 검토를 받지 않았다고 결과에 적는다.
2. `cryptography`를 lock에 추가한다. 별도 PR에서 Windows·Linux CI 설치를 확인한다.
3. "보호 FL"은 "중앙이 프로토콜을 따른다는 가정(semi-honest) 아래 개별 업데이트를 숨기는 보호 집계"로 쓰고, 위 한계 다섯 가지를 함께 적는다.
4. 양자화는 소수 비트 20, `clip = 2 × local_steps × learning_rate`다. coordinator가 `N × clip × 2^20 < 2^31`을 확인한다. G4 전에 학습된 release와 큰 판매자로 delta를 다시 잰다.

## 7. 다음 작업

1. `cryptography` lock PR 뒤 프로토콜 메시지 schema와 fixture를 만든다([인터페이스](interfaces.md) §7). 계약 변경이므로 소비자 확인이 필요하다.
2. 합성 보호 집계를 `commerce/tests/e2e/`의 selfcheck로 만들고 실패·재시도(이탈, 중복 제출, round 불일치, 수 미달)를 검사한다.
3. 결정 전에도 되는 일: protected가 평문으로 조용히 떨어지지 않고 실패해야 한다([아키텍처](architecture.md) §3). 판매자 FL client는 이미 그렇다. `commerce/tests/e2e/test_scaffold.py`가 enabled FL을 protected·synthetic_plaintext 두 모드 모두에서 `FeatureNotImplemented`로 고정한다. coordinator 쪽 같은 고정은 c1 서비스 PR(브랜치 `commerce/c/c1-service`)이 `FL_MODE=protected` 기동 실패로 추가한다.
