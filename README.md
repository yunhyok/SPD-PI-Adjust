# SPD PI Adjust

다중 SITE MLO·PCB의 PWR 채널별 임피던스 편차를 검토하고, 제거할 Decap 목록과 PowerSI에서 다시 열 새 SPD를 만드는 한국어 Windows 앱입니다.

[Windows x64 설치 파일과 HTML 안내서](https://github.com/yunhyok/SPD-PI-Adjust/releases/latest) · [사용 안내서 원문](docs/help.html) · [변경 이력](CHANGELOG.md) · [배포 구성요소 고지](packaging/notices/THIRD_PARTY_NOTICES.txt)

![합성 예제의 PI 곡선과 SITE별 변화](docs/main.png)

## 설치와 첫 실행

1. Releases의 `SPD-PI-Adjust-<버전>-Setup-x64.exe` 실행. 기본 경로는 `C:\Program Files\SPD PI Adjust`이며 설치 단계에서 다른 드라이브와 폴더를 지정할 수 있습니다.
2. 시작 메뉴에서 **SPD PI Adjust → 예제 열기** 선택. **DUT 자동 선택** 후 8/12개 확인. **선택 적용**을 누르면 원본 PI 곡선과 SITE별 값이 열립니다.
3. 왼쪽에서 VCORE와 VIO를 번갈아 선택해 100 MHz 원본 편차 확인. 두 채널의 체크와 공통 목표 5%를 유지하고 **튜닝 실행** 선택. VCORE는 17.67% → 예상 3.31%, 10개 제거. VIO는 1.28%로 추가 제거 0개.
4. SITE 0 행 더블클릭 → **구리층 읽기** → **Decap 선택**. 도면에는 DUT·LGA 등 주변 부품이 회색으로 함께 표시됩니다. 개별 체크로 예상값을 갱신할 수 있습니다. **추천 복원**은 해당 채널 전체의 선택을 되돌립니다.
5. **F1**에서 단계별 안내서를 열거나 그림을 포함한 HTML 파일로 저장합니다.

예제는 합성 데이터입니다. 실제 PowerSI 재해석에는 원본 설계가 필요합니다. 설치 파일은 디지털 서명이 없으며 릴리스에 SHA-256 목록을 함께 제공합니다. Windows 10/11 x64 대상. 사용 PC에 Python과 Excel을 별도로 설치할 필요가 없습니다.

## 실제 설계 작업

| 단계 | 입력 또는 동작 | 확인할 항목 |
|---|---|---|
| 1. 파일 열기 | 원본 SPD와 같은 상태의 .sNp 또는 .ts | 해석 조건과 Decap 상태의 일치 |
| 2. 포트 연결 | SPD의 .Port·NET과 Touchstone 주석 대조 | 한 NET에 한 포트, 전체 SITE의 측정 방향 |
| 3. 원본 PI 검토 | 왼쪽에서 채널 선택 후 곡선과 SITE 표 확인 | 채널별 튜닝 여부와 주파수·편차 1~3쌍 |
| 4. 튜닝 실행 | 예상 편차와 제거안 확인, 도면·구리층·SPICE 검토 | 용량, RefDes, 전원 핀에서 PAD까지의 거리 |
| 5. 결과 저장 | HTML 검토 보고서와 새 SPD | 추가 제거 부품의 Usage만 Disabled로 변경 |
| 6. 재해석 비교 | PowerSI에서 다시 얻은 Touchstone | 같은 방향의 실제 편차와 절대 임피던스 |

![설계 NET마다 DUT와 LGA를 구분해 측정 포트 선택](docs/ports.png)

포트명 또는 SPD 단자 정보가 모호하면 자동 선택을 보류합니다. NET·채널·SITE는 직접 수정할 수 있습니다. `U3_VCORE`와 `VCORE/3`은 모두 채널 VCORE, SITE 3으로 채웁니다. DUT 방향은 SPD의 생성 부품과 양극 핀, NET을 대조해 확인합니다. 포트 선택은 전체 S 행렬에서 Z를 구한 뒤 비교할 대각 원소를 지정합니다. 다른 포트는 개방 조건입니다.

일부 포트만 해석해 물리 포트 번호가 행렬 범위를 벗어나면 전체 별칭이 일대일로 대응할 때만 연결합니다. **포트** 열은 행렬 순번입니다. 예를 들어 `Port7_U3::U3_VCORE`에 대응하는 주석이 `Port[2] = U3-VCORE`이면 2번 행렬 값을 사용합니다. 미연결 DUT NET 수는 상태 표시줄과 보고서에서 확인할 수 있습니다.

### 채널별 PI 조정

파일을 읽고 필요한 포트 확인을 마치면 전체 대역의 원본 PI가 표시됩니다. **왼쪽 행 선택**은 곡선 조회와 목표 편집에 사용합니다. **행 앞의 체크박스**는 튜닝 여부를 정합니다. 기본값은 전체 채널 체크, 공통 100 MHz·5% 이하입니다.

| 작업 | 설정 방법 | 결과 |
|---|---|---|
| 개별 목표 | 행 더블클릭 또는 **선택 목표**(Ctrl+T) → 1~3쌍 입력 → **적용** | 오른쪽 곡선을 보면서 해당 채널의 목표 지정 |
| 일괄 목표 | Ctrl·Shift 또는 **전체 선택** → **선택 목표** → **적용** | 검색 결과에서 선택한 행에 같은 목표 지정 |
| 튜닝 켜기·끄기 | 각 행 체크 또는 여러 행 선택 후 **튜닝 켜기 / 끄기** | 꺼진 채널은 원본만 조회. 자동·수동 제거, 충족률, 재해석 판정, SPD 변경에서 제외 |
| 공통 목표 | **공통 목표** → 값 수정 → **적용** | 개별 목표가 없는 모든 채널에 적용 |
| 공통 복원 | 복원할 행을 고르고 **공통 복원** | 해당 행의 개별 목표를 해제하고 공통값 사용 |

**튜닝 실행(Ctrl+Enter)** 을 누르면 검색으로 가려진 행까지 체크한 모든 채널의 제거 후보를 계산합니다. **큰 용량도 탐색**은 튜닝 대상 전체에 적용합니다. 목표나 대상을 변경하면 이전 제거안과 재해석 비교가 해제됩니다. 저장하지 않은 수동 변경은 먼저 확인합니다.

같은 파일에서 다시 체크하면 개별 목표가 유지됩니다. 새 파일을 열면 모든 채널이 체크되고 개별 목표가 초기화됩니다. 공통 목표는 앱을 닫을 때까지 유지됩니다.

![원본 PI 곡선을 보며 왼쪽에서 VCORE 목표를 두 개 입력하고 VIO를 제외하는 화면](docs/conditions.png)

**재해석 비교**에서는 조정 대상 중 원본과 NET이 일치하는 채널의 목표 주파수만 확인합니다. 채널 전체가 빠지면 미포함으로 표시하고, 채널 내 일부 SITE가 누락되면 비교를 중지합니다. 포트 구성과 경계 조건이 다르면 변경 효과 해석에 주의할 것.

![합성 예제의 구리층, DUT PAD, 주변 부품 및 비활성화 대상](docs/map.png)

PI 곡선 오른쪽 위의 **전체 주파수**를 끄면 선택한 목표 주파수 주변을 확대합니다. 다시 켜면 Touchstone의 전체 구간을 표시합니다. 도면은 SPD의 `.Connect`·`.Component`·`.Part`·`.PadStackDef` 기록으로 모든 연결 부품의 몸체와 패드를 함께 그리며, **전체 면 / Top / Bottom / Bottom (반전)** 으로 면을 바꿉니다. 보드 외곽선은 읽지 않으므로 전체 형상은 부품과 패드의 위치로 확인합니다.

## CPU 병렬 처리와 CUDA

**분석 → 연산 설정** 또는 **Ctrl+E**로 작업 수, 계산 장치, 실제 처리 내역을 확인합니다. 설정 저장 후 설계를 다시 여세요.

- 대형 SPD와 Touchstone을 동시에 읽습니다. 연속된 숫자는 파일 구간별 프로세스에서 변환하고, 여러 채널의 제거 탐색은 기존 작업 프로세스에 분산합니다. CPU 행렬 연산은 주파수를 나눠 여러 스레드에서 처리합니다.
- 자동 모드에서는 64~256포트에 CUDA를 우선 적용합니다. **NVIDIA CUDA 우선**은 작은 파일도 GPU에서 시도합니다. **CPU 전용**과 작업 수 1을 함께 선택하면 순차 처리됩니다.
- NVIDIA 드라이버의 CUDA 12.0 이상 지원 및 연산 능력 7.5 이상 장치 필요. Windows 설치본은 별도 CUDA Toolkit이 필요 없습니다. 역행렬 수치 검증에 실패한 구간은 CPU로 재계산한 후 GPU를 다시 사용합니다. 장치 오류 시 CPU로 전환하고 이유를 표시합니다. GPU 가속 범위는 복소 배정밀도 행렬 변환입니다.
- GPU 전송 비용과 CPU 성능에 따라 실행 시간이 달라집니다. GPU 동작은 **NVIDIA CUDA 우선 → 예제 열기 → 선택 적용 → 연산**에서 장치명과 51점으로 확인합니다.

## 계산 기준과 한계

- 각 주파수와 전원 채널에서 SITE별 **|Zii|**를 비교합니다. **편차(%) = 100 × (최댓값 − 산술평균) / 산술평균**. 모든 주파수에서 조건을 충족해야 합니다. 주파수 샘플 사이에서는 복소 임피던스를 선형 보간하며 외삽하지 않습니다. 단위 환산의 반올림 차이(상대 1e-9 이내)만 있는 목표는 해당 샘플로 처리합니다.
- **선택 목표(Ctrl+T) → 1%↓**를 선택하거나 편차에 **1**을 입력합니다. **3% 미만**이 충족 기준이며, 1% 아래에서도 0%에 더 가까운 조합을 탐색합니다. 3.000%는 미달입니다. 다른 값은 입력한 상한 이하가 기준입니다. 예를 들어 100 MHz에는 1% 최소화, 10 MHz에는 10% 이하를 함께 적용할 수 있습니다.
- 일반 목표만 사용하면 모든 목표를 충족한 채널은 유지합니다. 최소 공칭 용량부터 같은 NET의 DUT PAD에 가까운 순서로 검토합니다. **큰 용량도 탐색**을 켜면 일반 목표 미달 또는 최소화 시 다른 용량도 비교합니다. 원래 충족한 목표와 각 주파수의 원본 최대 |Zii|를 보호합니다.
- 자동 추천 수량은 별도 상한 없이 탐색합니다. NET당 **20개 이상 또는 기존 활성 수량의 절반 이상**이 빠지거나 **특정 모델이 전부** 빠지면 채널 목록과 저장 확인창, 검토 보고서에 경고합니다. NET당 활성 Decap 1개 이상을 유지합니다.
- .PartialCkt의 선형 RLC 소자와 SPD의 물리 위치로 등가 회로를 구성합니다. 원본 Zii에 부품 제거 전후의 등가 임피던스 차이를 더합니다. 분산된 배치에는 거리 순서의 사다리 회로를 적용합니다. 주요 모델의 분포와 DUT 쪽 활성 부품 사이의 간격을 반영하고, 원본 |Zii|에 맞춰 공통 경로 성분을 주파수별로 보정합니다. 계수와 선택 방식은 안내서 09절에 공개합니다.
- **예상값은 후보 비교용입니다.** DUT 포트만으로 내부 전달 임피던스를 유일하게 복원할 수 없습니다. 실제 배선 경로·평면 전류·변경 후 상호 결합은 새로 해석하지 않습니다. 근사 계수는 한정된 설계 사례에서 조정했습니다. 다른 적층과 공진 구간에서는 오차가 커질 수 있습니다. 최종 판정은 반드시 PowerSI 재해석 결과를 사용할 것.
- 텍스트 SPD, 명시된 좌표 단위, 두 단자 PWR–GND Decap, 내장 수동 RLC 모델을 대상으로 합니다. 원본과 기존 파일을 덮어쓰지 않습니다. 변경 대상은 .Connect의 `Usage = 0b111000`이며 기존 비활성 부품은 보존합니다. 원본 변경 여부와 출력 바이트를 검사합니다.
- 구리 형상은 선택한 한 NET의 참고용 투영입니다. 폴리곤·원·직선 배선 등을 표시하며 생략된 형상이나 한도 도달은 안내합니다. 입력 파일은 PC에서 처리합니다. 검토 보고서에는 NET과 위치가 포함되므로 공유 범위에 주의하세요.

## 개발 및 빌드

Python 3.12 x64와 Inno Setup 6.3 이상(7 포함)의 `ISCC.exe` 사용. `ISCC.exe`는 PATH 또는 표준 설치 폴더에서 찾습니다. 저장소 루트에서 PowerShell로 실행합니다.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-build.txt
.\.venv\Scripts\python packaging/compile_cuda.py
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\python run_app.py
.\packaging\build.ps1
```

빌드 스크립트는 NVRTC를 통한 PTX 컴파일, 테스트, PyInstaller 번들, 내장 예제의 읽기·예측·새 SPD 저장 및 재파싱 검사, 설치 파일과 단일 HTML 안내서 생성을 수행합니다. 결과물은 `dist`에 생성됩니다. 설치된 실행 파일도 `--self-test`로 확인할 수 있습니다. GPU가 있으면 `--self-test-cuda`를 사용합니다. 종료 코드 0이면 통과이며 CUDA를 사용하지 못하면 GPU 검사에서 3을 반환합니다.

### 릴리즈

GitHub Actions의 **Build and release** 워크플로(`.github/workflows/release.yml`)가 같은 `packaging/build.ps1`을 Windows 러너에서 실행합니다. Pull request에서는 테스트, 번들 자체 검사, 설치 파일 생성, 설치 파일의 무인 설치와 설치본 자체 검사까지 확인하고 산출물을 14일간 보관합니다. 러너에는 NVIDIA GPU가 없으므로 CUDA 실행 경로는 GPU가 있는 PC에서 `--self-test-cuda`로 확인합니다.

1. `pi_adjust/__init__.py`, `docs/help.html`, `packaging/installer.iss`, `packaging/notices/THIRD_PARTY_NOTICES.txt`의 버전을 올리고 `CHANGELOG.md` 맨 위에 해당 버전의 절을 추가합니다. `tests/test_packaging.py`가 서로 일치하는지 검사합니다.
2. main에 병합한 뒤 Actions에서 **Build and release → Run workflow**를 main에서 `publish`를 켜고 실행합니다. 빌드가 통과하면 워크플로가 `v<버전>` 태그와 릴리즈를 만들고 설치 파일, HTML 안내서, SHA-256 목록을 올립니다. 같은 버전의 태그가 이미 있으면 빌드 전에 중단합니다.

## 참고 자료

- 기존 [Decap Adjustment](https://github.com/yunhyok/decap-adjustment)의 부품 상태 처리 및 거리 기준
- [IBIS Touchstone 2.0 사양](https://ibis.org/touchstone_ver2.0/touchstone_ver2_0.pdf)의 네트워크 데이터 및 기준 저항 표기
- [AMD UG583 배치 개요](https://docs.amd.com/r/en-US/ug583-ultrascale-pcb-design/Capacitor-Placement-Background)와 [장착 인덕턴스](https://docs.amd.com/r/en-US/ug583-ultrascale-pcb-design/Capacitor-Mounting-Inductance)의 설계상 고려 사항
- [Qt for Python 라이선스](https://doc.qt.io/qtforpython-6/licenses.html) 및 [Qt 공개 라이선스 안내](https://www.qt.io/development/open-source-lgpl-obligations)
- [NVIDIA CUDA Driver API](https://docs.nvidia.com/cuda/archive/12.0.1/cuda-driver-api/group__CUDA__EXEC.html) 및 [NVRTC](https://docs.nvidia.com/cuda/archive/12.0.1/nvrtc/index.html)
- [PyInstaller의 Windows 다중 프로세스 지원](https://pyinstaller.org/en/stable/common-issues-and-pitfalls.html#multi-processing)
