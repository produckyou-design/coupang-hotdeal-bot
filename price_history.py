"""SQLite 기반 가격 관측 이력, 단위가격 파싱, 카테고리 분류, 대기 큐 및 출처 쿨다운 관리 모듈."""

from __future__ import annotations

import hashlib
import math
import os
import re
import sqlite3
import statistics
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, NamedTuple, Optional, Tuple
from urllib.parse import parse_qs, urlparse

KST = timezone(timedelta(hours=9))

_IT_STRICT_KEYWORDS = (
    "그래픽카드", "노트북", "모니터", "태블릿", "아이패드", "갤럭시탭", "갤럭시북",
    "맥북", "lg전자", "lg 그램", "그램 ai", "울트라피씨", "자급제", "키보드", "마우스", "공유기", "이어폰", "헤드셋",
    "헤드폰", "스피커", "무선충전", "무선충전기", "충전 독", "충전독", "보조배터리", "충전기", "메모리카드", "외장하드",
    "외장ssd", "마이크로sd", "메인보드", "파워서플라이", "수랭쿨러", "공랭쿨러",
    "로봇청소기", "로봇 청소기", "무선청소기", "무선 청소기", "물걸레청소기", "공기청정기", "가습기", "제습기",
    "토스터기", "토스트기",
    "에어프라이어", "전자레인지", "커피머신", "에스프레소", "식기세척기", "음식물처리기",
    "건조기", "세탁기", "냉장고", "김치냉장고", "빔프로젝터", "웹캠", "캡처보드",
    "닌텐도", "플레이스테이션", "엑스박스", "스팀덱", "게이밍", "전자책", "리더기",
    "스마트워치", "갤럭시워치", "애플워치", "에어팟", "버즈",
    "미밴드", "스마트밴드",
    "애플티비", "애플 tv", "사운드바", "컨트롤러", "조이콘", "모니터암", "프린터", "스캐너",
    "전기면도기", "헤어드라이어", "헤어 드라이어", "드라이기", "전기밥솥", "전기압력밥솥", "전기포트",
    "로지텍", "키크론",
    "옴니북", "씽크패드", "아이디어패드", "젠북", "비보북", "서피스", "미니pc", "미니 pc",
)
_IT_TOKEN_RE = re.compile(
    r"(?:^|[^a-z0-9가-힣])(?:ssd|hdd|nvme|ram|cpu|gpu|nas|usb|oled|qled|uhd|fhd|qhd|4k|8k|ps5|xbox|pc|tv|144hz|165hz|240hz|360hz|mini\s*led|sdxc)(?:[^a-z0-9가-힣]|$)",
    re.IGNORECASE,
)
_IT_PHONE_DEVICE_RE = re.compile(
    r"스마트폰|아이폰|iphone|갤럭시\s*(?:s\d+|z|폴드|플립|a\d+)",
    re.IGNORECASE,
)
_IT_ACCESSORY_NOISE_RE = re.compile(
    r"케이스|보호필름|강화유리|액정보호|스트랩|카라비너|거치대|파우치|범퍼",
    re.IGNORECASE,
)


_NON_IT_CONSUMABLE_HEAD_RE = re.compile(
    r"(?:액체\s*세제|세탁\s*세제|주방\s*세제|식기세척기\s*(?:세제|린스|타블렛|캡슐|클리너|고체세제|분말세제)|"
    r"세탁조\s*클리너|세정제|석회\s*제거제|클리너\s*(?:액|티슈|패드|분말|정)|"
    r"면도\s*크림|쉐이빙\s*(?:폼|젤|크림)|애프터\s*쉐이브|"
    r"종이\s*호일|유산지|일회용\s*트레이|실리콘\s*용기|"
    r"더스트\s*백|먼지\s*봉투|물걸레\s*(?:패드|청소포|리필)|리필\s*(?:패드|필터|봉투|모|날)|"
    r"보호\s*필름|강화\s*유리|휴대폰\s*케이스|폰\s*케이스|실리콘\s*케이스|다이어리\s*케이스|"
    r"마우스\s*패드|장패드|클리닝\s*티슈|"
    r"(?:전자레인지|에어프라이어|오븐|식기세척기|건조기|세탁기|냉장고|커피머신|로봇청소기|청소기|공기청정기|가습기|제습기|프린터)\s*용|"
    r"에스프레소\s*(?:원두|캡슐(?!\s*(?:커피)?머신)|스틱|분말|파우더|커피(?!\s*머신)|음료|라떼|아메리카노|캔|병|포|티백)|"
    r"(?:건조기|세탁기)\s*(?:시트|볼|클리너|세제|탈취)|"
    r"(?:냉장고|전자레인지|전자렌지)\s*(?:정리|수납|바구니|트레이|용기|밥용기|냉동밥\s*용기|보관\s*용기|찜기|계란\s*찜기|라면기|조리기|그릇|도시락(?:통)?|덮개|커버|탈취|매트|선반)|"
    r"(?:전자레인지|에어프라이어)\s*[^\n]{0,15}(?:팝콘|만두|치킨|피자|떡볶이|라면|핫도그|돈까스|간식|과자|즉석밥))",
    re.IGNORECASE,
)


def _matches_it_device(text: str) -> bool:
    if not text:
        return False
    if _NON_IT_CONSUMABLE_HEAD_RE.search(text) and not re.search(r"본체\s*포함|패키지\s*세트", text):
        return False
    for kw in _IT_STRICT_KEYWORDS:
        if kw in text:
            return True
    if _IT_TOKEN_RE.search(text):
        return True
    if _IT_PHONE_DEVICE_RE.search(text) and not _IT_ACCESSORY_NOISE_RE.search(text):
        return True
    return False

_LIVING_KEYWORDS = (
    "휴지", "화장지", "롤휴지", "각티슈", "미용티슈", "물티슈", "키친타월", "핸드타월",
    "냅킨", "세제", "세탁세제", "주방세제", "섬유유연제", "다우니", "퍼실", "테크",
    "피지", "액체세제", "캡슐세제", "표백제", "산소계표백제", "과탄산소다", "베이킹소다",
    "구연산", "샴푸", "린스", "트리트먼트", "바디워시", "바디로션", "비누", "핸드워시",
    "치약", "칫솔", "가글", "치실", "면도기", "면도날", "질레트", "도루코", "쉬크",
    "로션", "수분크림", "선크림", "썬크림", "클렌징", "폼클렌징", "마스크팩", "화장솜",
    "생리대", "라이너", "탐폰", "기저귀", "하기스", "팸퍼스", "페넬로페", "배변패드",
    "고양이모래", "벤토나이트", "두부모래", "탈취제", "방향제", "페브리즈", "디퓨저",
    "락스", "곰팡이제거", "배수구", "변기세정", "청소포", "밀대", "행주", "수세미",
    "지퍼백", "위생백", "랩", "호일", "종이호일", "음식물봉투", "쓰레기봉투",
    "건전지", "알카라인", "멀티탭", "전구", "수건", "타월", "양말", "속옷", "팬티",
    "kf94", "kf80", "마스크", "밴드", "습윤밴드", "워셔액", "제습제", "물먹는하마",
    "세탁시트", "이염방지", "건조기시트", "롤클리너", "테이프클리너", "먼지제거",
    "핫팩", "손난로", "청소티슈", "물걸레", "세정제", "섬유탈취제", "키친타올",
    "칫솔모", "습기제거", "보관클립", "밀봉클립", "봉지집게",
    "크리넥스", "브리타", "압력솥", "냄비", "프라이팬", "후라이팬",
    "밀폐용기", "글라스락", "스타우브", "휘슬러",
    "마이비데", "비데티슈", "위생롤백", "위생백", "물약병", "약병", "공병",
    "거름망", "비닐봉투", "리필봉투",
    "면도크림", "쉐이빙폼", "쉐이빙젤", "바디크림", "핸드크림", "립밤",
    "시어버터", "바디버터", "코코아버터", "립버터",
    "버터나이프", "버터 나이프", "버터칼", "수면안대",
    "식기세척기세제", "식기세척기 세제", "세탁조클리너", "세탁조 클리너",
    "찜기", "밥용기", "냉동밥용기", "보관용기", "전자레인지용기", "전자레인지찜기",
    "계란찜기", "라면기", "조리기", "조리도구", "도시락통", "내열유리",
    "저울", "측정저울", "사료측정저울", "주방저울", "전자저울", "냉장고탈취제",
    "테팔", "매직핸즈", "궁중팬", "에그팬", "그릴팬",
)

_FOOD_KEYWORDS = (
    "생수", "먹는샘물", "삼다수", "백산수", "아이시스", "스파클", "에비앙", "탄산수",
    "트레비", "씨그램", "페리에", "아메리카노", "원두", "드립백", "캡슐커피", "믹스커피",
    "라떼", "콜드브루", "두유", "우유", "멸균우유", "요거트", "요구르트", "그릭요거트",
    "주스", "오렌지주스", "사과주스", "콜라", "사이다", "펩시", "코카콜라", "웰치스",
    "환타", "게토레이", "파워에이드", "포카리", "토레타", "몬스터", "레드불", "핫식스",
    "이온음료", "제로음료", "과자", "스낵", "초콜릿", "초코바", "트윅스", "스니커즈",
    "abc초콜릿", "에이비씨", "빅파이", "꼬북칩", "오감자", "포카칩", "프링글스",
    "젤리", "하리보", "마이구미", "사탕", "캔디", "쿠키", "비스킷", "크래커", "웨하스",
    "시리얼", "그래놀라", "오트밀", "프로틴", "단백질", "쉐이크", "닭가슴살",
    "라면", "컵라면", "신라면", "진라면", "안성탕면", "너구리", "짜파게티", "불닭",
    "우동", "소바", "파스타", "스파게티", "냉면", "쫄면", "비빔면", "쌀국수",
    "즉석밥", "햇반", "오뚜기밥", "현미밥", "백미", "잡곡", "찹쌀", "귀리",
    "김치", "포기김치", "묵은지", "만두", "비비고", "교자", "치킨", "너겟", "텐더",
    "돈까스", "탕수육", "소시지", "후랑크", "햄", "스팸", "리챔", "런천미트", "베이컨",
    "삼겹살", "목살", "항정살", "앞다리", "소고기", "한우", "차돌박이", "갈비", "부채살",
    "돼지고기", "오리고기", "훈제오리", "연어", "고등어", "갈치", "새우", "오징어",
    "참치", "동원참치", "사조참치", "골뱅이", "황도", "백도", "통조림",
    "죽", "스프", "카레", "짜장", "소스", "케첩", "마요네즈", "머스타드", "간장",
    "고추장", "된장", "쌈장", "올리브유", "아보카도오일", "식용유", "카놀라유", "참기름",
    "들기름", "설탕", "알룰로스", "스테비아", "소금", "후추", "아몬드", "호두", "캐슈넛",
    "피스타치오", "견과", "아이스크림", "하겐다즈", "나뚜루", "밀키트", "도시락", "샐러드",
    "사과", "귤", "천혜향", "레드향", "오렌지", "바나나", "포도", "샤인머스캣", "토마토",
    "방울토마토", "고구마", "감자", "양파", "마늘", "도시락김", "조미김", "김자반", "재래김",
    "구운김", "미역", "다시마", "멸치", "어묵", "떡볶이", "가래떡", "떡", "빵", "식빵",
    "모닝빵", "베이글", "카스테라", "케이크", "홍삼", "정관장", "비타민", "유산균",
    "락토핏", "오메가3", "루테인", "밀크씨슬", "마그네슘", "아연", "콜라겐", "영양제",
    "사료", "고양이사료", "강아지사료", "츄르", "개껌", "반려동물간식", "국밥", "설렁탕",
    "육개장", "곰탕", "갈비탕", "부대찌개", "된장찌개", "김치찌개", "핫도그", "피자",
    "오리온", "미쯔", "오뜨", "치즈", "황치즈", "블루베리", "퓨레", "즙", "케익",
    "보리차", "하늘보리", "계란과자", "당뇨식", "케어웰", "호밍스", "사골", "진곰탕",
    "멸균", "유기농", "크라운", "해태", "농심", "오뚜기", "삼양", "팔도", "빙그레",
    "매일", "남양", "서울우유", "동서", "맥심", "카누", "청정원", "풀무원", "하림",
    "사조", "동원", "칠성", "나랑드", "스프라이트", "닥터페퍼", "파인애플", "복숭아",
    "망고", "딸기", "초코파이", "몽쉘", "카스타드", "새우깡", "감자칩", "팝콘", "크런키",
    "로아커", "누텔라", "디저트", "음료", "녹차", "홍차", "콤부차", "유자차", "아몬드브리즈", "오트사이드",
    "오쏘몰", "연두", "요리에센스",
    "다이제", "닥터유", "치토스", "콘칲", "콘칩", "롯데웰푸드", "가나초콜릿",
    "프리미엄 가나", "가나 초코", "칸쵸", "홈런볼", "빈츠", "오예스", "마가렛트",
    "쿠크다스", "빼빼로", "꼬깔콘", "맛동산", "비쵸비", "마카다미아", "제크", "버터링",
    "초코하임", "화이트하임", "에너지바", "프로틴바", "단백질바",
    "소다", "애사비", "탄산음료", "에이드", "아이스티", "식혜", "미닛메이드", "코코팜",
    "빅토리아", "더빅토리아",
    "육수", "가쓰오", "갈아만든배", "배음료", "약과", "혼쯔유", "쯔유", "진국",
    "참치액", "액젓", "미숫가루", "율무차", "핫초코", "코코아", "누룽지", "뻥튀기",
    "강정", "전병", "고래밥", "양파링", "스윙칩", "허니버터칩", "참크래커",
    "헛개차", "옥수수수염차", "우엉차", "메밀차", "둥굴레차", "루이보스",
    "버터", "가염버터", "무염버터", "생크림", "휘핑크림", "마가린", "연유",
    "크림치즈", "모짜렐라", "파마산", "체다", "요플레", "달걀", "계란",
    "두부", "콩나물", "소면", "당면", "밀가루", "부침가루", "튀김가루",
    "빵가루", "메이플시럽", "잼", "벌꿀", "아카시아꿀", "야생화꿀", "사양꿀", "마누카꿀", "잡화꿀", "발사믹", "드레싱",
    "육포", "건포도", "크랜베리", "건과일",
    "슈크림", "티라미수", "마카롱", "와플", "도넛", "크루아상", "까르보나라", "리조또", "푸딩",
    "바닐라크림", "초코크림", "우유크림", "밀크크림", "커스터드크림", "사워크림",
    "콩물", "국산콩", "유정란", "백색란", "동물복지란", "훈제란", "구운란", "특란",
    "골드파인", "델몬트", "다시팩", "오렌지", "키위", "블루베리", "샤인머스켓",
    "자두", "체리", "포도", "레몬", "수박", "멜론", "참외", "곶감",
    "아보카도", "올리브유", "식용유", "카놀라유", "참기름", "들기름",
    "단팥빵", "다시다", "간장게장", "양념게장", "게장",
    "맵짤이", "흑돼지", "왕구이", "양념구이", "떡갈비", "분식", "가공육",
    "한돈", "뒷다리", "앞다리살", "찌개용", "불고기", "통닭", "닭갈비",
    "산과들에", "달밤", "맛밤", "군밤", "약밤", "깐밤", "알밤",
    "생강청", "유자청", "레몬청", "자몽청", "과일청", "매실청",
    "분유", "앱솔루트", "압타밀", "산양분유",
)

_FOOD_COUPANG_CAT_PREFIXES = (
    "식품", "로켓프레시", "신선식품", "가공식품", "음료", "과자", "간식", "유제품",
)
_NON_FOOD_COUPANG_CAT_GENERAL_PREFIXES = (
    "반려", "애완", "홈인테리어", "가구", "스포츠", "레저",
    "도서", "문구", "완구", "취미", "공구", "철물", "패션", "의류", "자동차",
)
_LIVING_COUPANG_CAT_PREFIXES = (
    "생활용품", "주방용품", "출산", "유아", "뷰티", "화장품", "욕실",
)
_NON_FOOD_TITLE_RE = re.compile(
    r"버터\s*(?:나이프|칼|커터|스패출러|디쉬|케이스|보관함)|버터플라이|탁구|라켓|수면\s*안대|안대|꿀잠|베개|이불|매트리스|시어버터|바디버터|코코아버터|립버터|저울|측정기|계량기"
)


def classify_deal_category(title: str, body_text: str = "", coupang_category: str = "") -> str:
    """제목·본문·쿠팡 공식 카테고리를 기반으로 딜 카테고리를 분류('food' | 'living' | 'it' | 'general')."""
    title_l = (title or "").lower()
    body_l = (body_text or "").lower()
    cc = str(coupang_category or "").strip()
    combined = f"{title_l} {body_l}".strip()
    if not combined and not cc:
        return "general"

    # IT 가전/PC 부품은 우선 판별 (단, '커피' 등이 함께 있는 커피머신도 IT/가전으로)
    if _matches_it_device(title_l):
        return "it"

    is_pet_title = bool(_BROAD_FIELD_PATTERNS[0][1].search(title_l))
    is_non_food_title = bool(is_pet_title or _NON_FOOD_TITLE_RE.search(title_l))

    # 신뢰할 수 있는 쿠팡 공식 카테고리를 제목 키워드보다 우선 적용
    if cc:
        if cc.startswith(_NON_FOOD_COUPANG_CAT_GENERAL_PREFIXES):
            return "general"
        if cc.startswith(_LIVING_COUPANG_CAT_PREFIXES):
            return "living"
        if cc.startswith(_FOOD_COUPANG_CAT_PREFIXES) and not is_non_food_title:
            return "food"

    # 생활용품은 식품보다 먼저 검사 ('물티슈', '주방세제', '핸드워시' 등의 오분류 방지)
    for kw in _LIVING_KEYWORDS:
        if kw in title_l:
            return "living"

    if is_non_food_title:
        return "general"

    for kw in _FOOD_KEYWORDS:
        if kw in title_l:
            return "food"

    # 제목으로 판별되지 않은 경우 본문 힌트 보조 확인 (제목 핵심어가 비가전 소모품·뷰티 등일 때는 본문 IT 오인 차단)
    has_non_it_title_hint = bool(
        _NON_IT_CONSUMABLE_HEAD_RE.search(title_l)
        or any(pat.search(title_l) for _, pat in _BROAD_FIELD_PATTERNS)
    )
    if not has_non_it_title_hint and _matches_it_device(body_l):
        return "it"
    for kw in _LIVING_KEYWORDS:
        if kw in body_l:
            return "living"
    if not is_non_food_title:
        for kw in _FOOD_KEYWORDS:
            if kw in body_l:
                return "food"

    return "general"


_EXPLICIT_COSMETIC_TITLE_RE = re.compile(
    r"선크림|선쿠션|선스틱|썬크림|(?:수분|핸드|바디|아이|시카|보습|영양|재생|미백|탄력|진정|주름|안티에이징|톤업|비비|cc|bb)\s*크림"
    r"|클렌징|파운데이션|립스틱|립틴트|립밤|마스카라|아이섀도|마스크\s*팩|토너\s*패드|토너|쿠션\s*팩트"
    r"|바세린|멀티밤|시카밤|시카플라스트|향수|세럼|앰플|로션|미스트|아이브로우|블러셔|컨실러|갈색병|어성초"
    r"|(?:시어|바디|코코아|립)\s*버터|화장품|스킨케어",
    re.IGNORECASE,
)
_FOOD_CREAM_OR_DESSERT_RE = re.compile(
    r"(?:생|아이스|휘핑|슈|커스터드|바닐라|초코|버터|딸기|밀크|우유|치즈|연유|사워|코코넛|땅콩|헤이즐넛|쿠키앤|요거트)\s*크림"
    r"|크림\s*(?:치즈|스프|파스타|빵|우동|소스|케이크|케익|파이|쿠키|비스킷|샌드|와플|롤|도넛|라떼|커피|소다|리조또|떡볶이|카레|슨)"
    r"|몽쉘|케이크|케익|초코파이|카스타드|오예스|티라미수|마카롱|까르보나라|푸딩"
)

_BROAD_FIELD_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("pet", re.compile(r"강아지|고양이|반려\s*[견묘동]|애견|애묘|캣타워|배변\s*패드|펫푸드|츄르|로얄\s*캐닌|(?:건식|습식)\s*사료")),
    ("beauty", re.compile(r"선크림|선쿠션|선스틱|썬크림|수분\s*크림|클렌징\s*폼|클렌징\s*오일|파운데이션|립스틱|립틴트|마스카라|아이섀도|마스크\s*팩|토너\s*패드|쿠션\s*팩트|바세린|멀티밤|향수|메이크업|화장품|레티놀|(?<!요리)에센스|세럼|앰플|로션|(?<!생)(?<!아이스)(?<!휘핑)(?<!슈)(?<!커스터드)(?<!바닐라)(?<!초코)(?<!버터)(?<!딸기)(?<!밀크)(?<!우유)(?<!치즈)(?<!연유)(?<!사워)(?<!코코넛)(?<!땅콩)(?<!헤이즐넛)(?<!쿠키앤)(?<!요거트)크림(?!\s*(?:치즈|스프|파스타|빵|우동|소스|케이크|케익|파이|쿠키|비스킷|샌드|와플|롤|도넛|라떼|커피|소다|리조또|떡볶이|카레|슨))|아이브로우|블러셔|컨실러|미스트|토너(?!\s*(?:카트리지|프린터|레이저))|갈색병|시카플라스트|시카밤|어성초")),
    ("camp", re.compile(r"텐트|캠핑\s*의자|캠핑\s*체어|캠핑\s*테이블|캠핑\s*랜턴|캠핑\s*버너|침낭|타프|코펠|등산\s*스틱|등산\s*배낭|낚싯대|낚시대|아이스박스|보냉백|화롯대")),
    ("sports", re.compile(r"덤벨|아령|케틀벨|요가매트|폼롤러|실내자전거|축구공|농구공|배드민턴|테니스|골프공|골프|수경|줄넘기|런닝머신|헬스\s*장갑|풀업|치닝디핑|러닝화")),
    ("car", re.compile(r"와이퍼|엔진오일|차량용|블랙박스|카매트|트렁크\s*매트|세차\s*타월|워셔액|타이어|불스원|연료첨가제|하이패스|자동차")),
    ("interior", re.compile(r"매트리스|소파|쇼파|거실장|협탁|식탁|책장|책상|서랍장|암막\s*커튼|침대\s*프레임|차렵\s*이불|이불|토퍼|베개|카페트|(?<!플)러그|인테리어\s*조명|행거|수납장|의자|스툴")),
    ("books", re.compile(r"그림책|동화책|그림사전|학습만화|참고서|문제집|수험서|소설책|장편소설|에세이|볼펜|만년필|형광펜|색연필|스케치북|복사용지|다이어리|포스트잇|도서|문구|노트(?!북)")),
    ("hobby", re.compile(r"레고|보드게임|직소퍼즐|프라모델|피규어|미니카|블록완구|인형놀이|봉제인형|무선조종|플레이도우|장난감|완구|퍼즐|슬라임|캐치티니핑")),
    ("tools", re.compile(r"전동\s*드릴|해머\s*드릴|임팩(?:트)?\s*드라이버|전동\s*드라이버|드릴\s*비트|공구\s*세트|토크\s*렌치|몽키\s*스패너|전동톱|레이저\s*거리|글루건|육각\s*렌치|공구함|니퍼|펜치|줄자")),
    ("garden", re.compile(r"분갈이\s*흙|배양토|모종삽|전지\s*가위|원예\s*가위|화분|식물\s*영양제|채소\s*모종|다육\s*식물|공기\s*정화\s*식물|꽃\s*씨앗")),
    ("clothes", re.compile(r"셔츠|맨투맨|후드티|후드집업|바지|팬츠|슬랙스|조거팬츠|트레이닝복|운동복|수영복|잠옷|파자마|원피스|카디건|가디건|패딩|재킷|자켓|점퍼|바람막이|코트|블라우스|양말|속옷|팬티(?!형)|드로즈|브래지어|레깅스|스웨터|니트(?!릴)|스커트|운동화|스니커즈|슬리퍼|샌들|부츠|백팩|크로스백|토트백|타이즈|크록스|클로그|넥워머|목토시|목도리|머플러|비니|방한\s*장갑|겨울\s*장갑|바라클라바|방한\s*마스크|풋\s*워머|수면\s*양말|보온\s*내의|발열\s*내의|히트텍")),
)

_COUPANG_CAT_TO_BROAD_FIELD: Tuple[Tuple[str, str], ...] = (
    ("뷰티", "beauty"),
    ("가전디지털", "it"),
    ("반려", "pet"),
    ("애완", "pet"),
    ("자동차", "car"),
    ("도서", "books"),
    ("문구", "books"),
    ("공구", "tools"),
    ("철물", "tools"),
    ("완구", "hobby"),
    ("취미", "hobby"),
    ("스포츠", "sports"),
    ("레저", "sports"),
    ("패션", "clothes"),
    ("홈인테리어", "interior"),
    ("가구", "interior"),
    ("식품", "food"),
    ("로켓프레시", "food"),
    ("생활용품", "living"),
    ("주방용품", "living"),
    ("출산", "living"),
    ("유아", "living"),
)


def classify_broad_field(title: str, coupang_category: str = "") -> str:
    """꿀템봇 14개 대분류 체계(food/living/it/beauty/clothes/interior/hobby/pet/sports/camp/car/books/tools/garden)로 분류."""
    t = str(title or "").strip()
    tl = t.lower()
    cc = str(coupang_category or "").strip()
    # 책 제목의 식품·동물명, 반려동물 사료의 원재료는 상품 자체의 분야가 아니다.
    if cc.startswith("도서"):
        return "books"
    if cc.startswith(("반려", "애완")):
        return "pet"
    if tl:
        # 반려동물 우선(샴푸·영양제 오분류 방지)
        if _BROAD_FIELD_PATTERNS[0][1].search(tl):
            return "pet"
        # 가전·IT 엄격 키워드 우선(세탁기·의류관리기 등 오분류 방지, 단 소모품/리필 헤드명사 제외)
        is_consumable_head = bool(
            _NON_IT_CONSUMABLE_HEAD_RE.search(tl) and not re.search(r"본체\s*포함|패키지\s*세트", tl)
        )
        if not is_consumable_head:
            for kw in _IT_STRICT_KEYWORDS:
                if kw in tl:
                    return "it"
            if _IT_TOKEN_RE.search(tl) or re.search(r"전동\s*칫솔|구강세정기|전기\s*면도기|헤어\s*드라이어|고데기", tl):
                return "it"
        if cc.startswith(_FOOD_COUPANG_CAT_PREFIXES) and not _EXPLICIT_COSMETIC_TITLE_RE.search(tl) and not _NON_FOOD_TITLE_RE.search(tl):
            return "food"
        if re.search(r"분유|앱솔루트|압타밀|산양분유", tl) and not re.search(r"저울|케이스|워머|제조기|포트|세정제|보관함|스푼|분유솔", tl):
            return "food"
        for field_key, pat in _BROAD_FIELD_PATTERNS[1:]:
            if pat.search(tl):
                if field_key == "beauty":
                    if re.search(r"프린터|레이저|복합기|잉크|카트리지|정품\s*토너|clt-|cf\d|107a|tn-\d", tl):
                        return "it"
                    if re.search(r"요리\s*에센스|연두|맛술|간장|소스|조미료", tl):
                        return "food"
                    if not _EXPLICIT_COSMETIC_TITLE_RE.search(tl) and _FOOD_CREAM_OR_DESSERT_RE.search(tl):
                        return "food"
                if field_key == "clothes" and re.search(r"의류용|의류세제|섬유유연제|옷걸이|옷장|의류압축", tl):
                    return "living"
                return field_key
    base = classify_deal_category(t, "", cc)
    if base in ("food", "living", "it"):
        return base
    if cc:
        for token, field_key in _COUPANG_CAT_TO_BROAD_FIELD:
            if token in cc:
                return field_key
    return "general"


_UNIT_BUCKET_RULES: Tuple[Tuple[str, Tuple[str, ...], re.Pattern[str], Optional[re.Pattern[str]]], ...] = (
    ("water", ("per_100ml",), re.compile(r"생수|먹는샘물|삼다수|백산수|아이시스|동원샘물|탐사수|몽베스트|깊을수록|풀무원샘물|석수|평창수|에비앙|스파클\s*(?:생수|무라벨|먹는샘물|2l|500ml)"), re.compile(r"탄산|에이드|주스|비타민|종이컵|일회용컵|플라스틱컵|컵|텀블러|물병|보온병|용기|정수기|워셔액")),
    ("sparkling_soda", ("per_100ml",), re.compile(r"탄산수|트레비|씨그램|페리에|콜라|사이다|펩시|코카콜라|칠성|나랑드|제로콜라|닥터페퍼"), re.compile(r"종이컵|일회용컵|플라스틱컵|컵|텀블러|시럽|원액|캔들|방향제|립밤")),
    ("milk_soy", ("per_100ml",), re.compile(r"멸균우유|흰우유|우유|두유|아몬드브리즈|오트사이드|삼육두유|베지밀"), re.compile(r"바디|로션|크림|비누|샴푸|케이크|빵|과자|종이컵|일회용컵|컵|텀블러|용기|디스펜서")),
    ("coffee_rtd", ("per_100ml",), re.compile(r"아메리카노|콜드브루|캔커피|페트커피|커피음료|블랙커피"), re.compile(r"원두|드립|캡슐|스틱|믹스|머신|종이컵|일회용컵|컵|텀블러|용기|디스펜서")),
    ("coffee_capsule", ("per_캡슐", "per_개"), re.compile(r"캡슐\s*커피|네스프레소\s*호환|일리\s*캡슐|스타벅스\s*캡슐|돌체구스토\s*캡슐"), re.compile(r"머신|홀더|거치대|보관함")),
    ("chicken_breast", ("per_100g",), re.compile(r"닭가슴살"), re.compile(r"소시지|소세지|핫바|만두|볶음밥|스테이크|볼|큐브|간식|강아지|고양이|사료")),
    ("ramen", ("per_봉", "per_개"), re.compile(r"신라면|진라면|안성탕면|너구리|짜파게티|불닭볶음면|삼양라면|열라면|참깨라면|비빔면|팔도비빔면|오징어짬뽕"), re.compile(r"컵|큰사발|소컵|용기|스낵|과자")),
    ("instant_rice", ("per_개", "per_100g"), re.compile(r"즉석밥|햇반|오뚜기밥|쎈쿡"), re.compile(r"컵반|국밥|비빔밥|덮밥|죽|볶음밥")),
    ("wipes", ("per_매", "per_100매"), re.compile(r"물티슈|아기물티슈|유아물티슈"), re.compile(r"청소|물걸레|세정|비데|화장실|변기|주방|자동차|강아지|고양이|펫|리필캡")),
    ("tissue_roll", ("per_롤",), re.compile(r"두루마리|롤\s*화장지|롤\s*휴지|화장지"), re.compile(r"키친|물티슈|미용|각티슈|갑티슈|핸드타월")),
    (
        "laundry_detergent",
        ("per_100ml",),
        re.compile(
            r"세탁\s*세제|액체\s*세제|섬유\s*유연제|다우니|퍼실|샤프란|액츠|리큐|피죤|스너글"
            r"|(?:(?<!레드)비트|스파크|피지|테크|아우라)\s*(?:세탁|액체|세제|섬유|유연제|실내건조|드럼|일반|리필|본품|파워|딥클린|디클린|베이킹소다|퍼퓸\s*유연제)"
            r"|(?:실내건조|드럼용|세탁용)\s*(?:비트|스파크|피지|테크|아우라)"
        ),
        re.compile(
            r"캡슐|시트|가루|분말|주방|식기세척기|표백|얼룩|종이컵|일회용컵|플라스틱컵|컵|텀블러|용기|디스펜서"
            r"|주스|즙|착즙|사과|당근|음료|원액|워셔액|차량용|엔진오일|첨가제"
            r"|바디워시|샴푸|린스|토너|로션|크림|에센스|클렌징|화장품|모공"
        ),
    ),
    ("diaper", ("per_매", "per_개"), re.compile(r"기저귀|하기스|팸퍼스|페넬로페|나비잠|보솜이"), re.compile(r"수영장|방수|매트|가방|휴지통|리필봉투|성인")),
    ("pet_litter", ("per_100g",), re.compile(r"고양이\s*모래|벤토나이트|두부\s*모래|카사바\s*모래"), re.compile(r"삽|매트|화장실|탈취")),
    ("pet_pad", ("per_매", "per_100매"), re.compile(r"배변\s*패드"), re.compile(r"판|트레이|홀더|기저귀")),
    ("protein_powder", ("per_100g",), re.compile(r"프로틴\s*파우더|웨이\s*프로틴|단백질\s*파우더|단백질\s*보충제|하이뮨\s*프로틴|셀렉스\s*프로틴"), re.compile(r"음료|드링크|바|쉐이크\s*팩|보틀|통")),
    ("wet_cat_treat", ("per_개", "per_포"), re.compile(r"츄르|짜먹는\s*고양이|고양이\s*간식\s*스틱"), re.compile(r"사료|캔|동결")),
    ("dishwasher_detergent", ("per_100ml", "per_개", "per_정", "per_알"), re.compile(r"식기세척기\s*(?:세제|액체세제|타블렛|캡슐|올인원|고체세제)|피니쉬|프로쉬\s*식기"), re.compile(r"식기세척기\s*(?:본체|설치|12인용|14인용|6인용|8인용)|수세미|식기건조")),
    ("dish_detergent", ("per_100ml",), re.compile(r"주방\s*세제|설거지\s*세제|(?:참그린|자연퐁|퐁퐁|프릴|트리오)(?!.*식기세척기)"), re.compile(r"식기세척기|세탁|섬유|수세미|장갑|디스펜서")),
    ("shampoo_bodywash", ("per_100ml",), re.compile(r"샴푸|바디\s*워시|바디\s*클렌저"), re.compile(r"강아지|고양이|애견|펫|유아|아기|여행용|샘플|염색|탈모\s*앰플|브러쉬")),
    ("canned_tuna_ham", ("per_100g",), re.compile(r"동원\s*참치|사조\s*참치|고추\s*참치|살코기\s*참치|스팸|리챔|런천미트"), re.compile(r"참치액|소스|김치찌개|볶음밥|선물세트|고양이|사료")),
    ("cooking_oil", ("per_100ml",), re.compile(r"식용유|카놀라유|포도씨유|해바라기유|옥수수유|올리브유|아보카도\s*오일"), re.compile(r"클렌징|바디|헤어|에센셜|아로마|마사지|캡슐|영양제")),
    ("frozen_dumpling", ("per_100g",), re.compile(r"비비고\s*왕교자|왕교자|군만두|물만두|김치만두|고기만두"), re.compile(r"소스|간장|전골냄비|찜기")),
    ("tea_beverage", ("per_100ml",), re.compile(r"보리차|하늘보리|헛개차|옥수수\s*수염차|우엉차|녹차\s*음료|콤부차|아이스티"), re.compile(r"티백|분말|스틱|가루|원액|시럽|선물세트|텀블러|컵")),
)


def classify_unit_bucket(title: str, metric_type: str = "") -> str:
    """동종 생필품 표준 단가 이상치 비교용 엄격 버킷 키 반환(비표준/이종 상품은 빈 문자열)."""
    t = str(title or "").strip().lower()
    mt = str(metric_type or "").strip()
    if not t or not mt:
        return ""
    for bucket, allowed_metrics, inc_re, exc_re in _UNIT_BUCKET_RULES:
        if mt not in allowed_metrics:
            continue
        if inc_re.search(t) and (exc_re is None or not exc_re.search(t)):
            return bucket
    return ""


_UNIT_BUCKET_VALUE_BOUNDS: Dict[Tuple[str, str], Tuple[float, float]] = {
    ("water", "per_100ml"): (5.0, 400.0),
    ("sparkling_soda", "per_100ml"): (10.0, 600.0),
    ("milk_soy", "per_100ml"): (20.0, 800.0),
    ("coffee_rtd", "per_100ml"): (30.0, 1500.0),
    ("laundry_detergent", "per_100ml"): (20.0, 1500.0),
    ("wipes", "per_매"): (3.0, 200.0),
    ("wipes", "per_100매"): (300.0, 15000.0),
    ("tissue_roll", "per_롤"): (100.0, 3000.0),
    ("ramen", "per_봉"): (200.0, 4000.0),
    ("ramen", "per_개"): (200.0, 4000.0),
    ("instant_rice", "per_개"): (400.0, 5000.0),
    ("instant_rice", "per_100g"): (150.0, 2500.0),
    ("chicken_breast", "per_100g"): (300.0, 5000.0),
    ("diaper", "per_매"): (50.0, 1500.0),
    ("diaper", "per_개"): (50.0, 1500.0),
    ("pet_litter", "per_100g"): (30.0, 2000.0),
    ("pet_pad", "per_매"): (15.0, 600.0),
    ("pet_pad", "per_100매"): (1500.0, 40000.0),
    ("coffee_capsule", "per_캡슐"): (100.0, 2500.0),
    ("coffee_capsule", "per_개"): (100.0, 2500.0),
    ("protein_powder", "per_100g"): (500.0, 15000.0),
    ("wet_cat_treat", "per_개"): (100.0, 3000.0),
    ("wet_cat_treat", "per_포"): (100.0, 3000.0),
    ("dishwasher_detergent", "per_100ml"): (15.0, 1500.0),
    ("dishwasher_detergent", "per_개"): (15.0, 1500.0),
    ("dishwasher_detergent", "per_정"): (15.0, 1500.0),
    ("dishwasher_detergent", "per_알"): (15.0, 1500.0),
    ("dish_detergent", "per_100ml"): (15.0, 1200.0),
    ("shampoo_bodywash", "per_100ml"): (25.0, 2500.0),
    ("canned_tuna_ham", "per_100g"): (150.0, 4000.0),
    ("cooking_oil", "per_100ml"): (30.0, 3500.0),
    ("frozen_dumpling", "per_100g"): (100.0, 3000.0),
    ("tea_beverage", "per_100ml"): (10.0, 800.0),
}


def is_valid_unit_bucket_value(bucket: str, metric_type: str, value: Optional[float]) -> bool:
    """표준 단가 버킷별 현실 범위(이상치·오염 표본 차단) 검증."""
    ub = str(bucket or "").strip()
    mt = str(metric_type or "").strip()
    if not ub or not mt or value is None:
        return False
    try:
        v = float(value)
    except (TypeError, ValueError):
        return False
    if v <= 0:
        return False
    bounds = _UNIT_BUCKET_VALUE_BOUNDS.get((ub, mt))
    if bounds is None:
        return True
    lo, hi = bounds
    return lo <= v <= hi


MIN_UNIT_METRIC_SPEC_AMOUNT = 5.0
MIN_PER_100G_VALUE = 15.0
MIN_PER_100ML_VALUE = 5.0
MAX_PER_100_METRIC_VALUE = 200_000.0


def is_sane_unit_metric(
    metric_type: str,
    metric_value: Optional[float],
    total_price: int = 0,
) -> bool:
    """단위가격(per_100g/per_100ml/수량 단가)이 물리적·상식적 범위인지 검증."""
    mt = str(metric_type or "").strip()
    if metric_value is None:
        return False
    try:
        v = float(metric_value)
    except (TypeError, ValueError):
        return False
    if not math.isfinite(v) or v <= 0:
        return False
    tp = int(total_price or 0)
    if mt == "per_100g":
        if not (MIN_PER_100G_VALUE <= v <= MAX_PER_100_METRIC_VALUE):
            return False
        if tp > 0 and (tp * 100.0 / v) < MIN_UNIT_METRIC_SPEC_AMOUNT:
            return False
        return True
    if mt == "per_100ml":
        if not (MIN_PER_100ML_VALUE <= v <= MAX_PER_100_METRIC_VALUE):
            return False
        if tp > 0 and (tp * 100.0 / v) < MIN_UNIT_METRIC_SPEC_AMOUNT:
            return False
        return True
    return True


_COUNT_UNIT_TIER1 = {
    "개", "개입", "입", "병", "캔", "봉", "봉지", "포", "매", "매입", "장", "롤", "정", "캡슐", "페트", "알", "통", "마리",
}
_COUNT_UNIT_TIER2 = {"팩", "박스", "상자", "묶음", "세트"}
_STRICT_OUTER_UNITS = {"박스", "상자", "묶음", "세트"}
_COUNT_UNIT_CANON = {"개입": "개", "매입": "매", "입": "개", "봉지": "봉", "페트": "병"}
_ALL_COUNT_UNITS = _COUNT_UNIT_TIER1 | _COUNT_UNIT_TIER2
_ALL_COUNT_UNIT_ALT = "개입|매입|개|봉지|봉|병|캔|팩|입|롤|매|장|정|캡슐|포|페트|알|통|마리|박스|상자|묶음|세트"
_INNER_PACK_UNITS = {"개입", "매입", "입", "매", "장", "정", "캡슐", "알", "포", "롤"}
_BAG_100_KEYWORDS = ("롤백", "위생백", "지퍼백", "비닐봉투", "쓰레기봉투", "음식물봉투", "종량제", "위생장갑", "비닐장갑")
_SHEET_100_KEYWORDS = ("물티슈", "화장솜", "티슈", "냅킨", "종이호일", "배변패드", "키친타월", "키친타올")
_NUM_COMMAS_RE = r"(?:\d{1,3}(?:,\d{3})+|\d+)"

_PURCHASE_LIMIT_INLINE_RE = re.compile(
    rf"(?:"
    rf"(?:1\s*인(?:\s*당)?)[ \t]*[:：]?[ \t]*(?:(?:1\s*회|1\s*일|일일|당일|최대)\s*){{0,2}}{_NUM_COMMAS_RE}\s*(?:{_ALL_COUNT_UNIT_ALT})\s*(?:최대|구매|주문|수량)?\s*(?:제한|한정|가능|까지|이하)"
    rf"|(?:인당|계정당|아이디당|id\s*당|주문당|1\s*회당|회원당)[ \t]*[:：]?[ \t]*(?:(?:1\s*회|1\s*일|일일|당일|최대)\s*){{0,2}}{_NUM_COMMAS_RE}\s*(?:{_ALL_COUNT_UNIT_ALT})(?:\s*(?:구매|주문|수량)?\s*(?:제한|한정|가능|까지|이하))?"
    rf"|1\s*인(?:\s*당)?[ \t]*[:：]?[ \t]*최대[ \t]*{_NUM_COMMAS_RE}\s*(?:{_ALL_COUNT_UNIT_ALT})(?:\s*(?:구매|주문|수량)?\s*(?:제한|한정|가능|까지|이하))?"
    rf"|1\s*회[ \t]*최대[ \t]*{_NUM_COMMAS_RE}\s*(?:{_ALL_COUNT_UNIT_ALT})(?:\s*(?:구매|주문|수량)?\s*(?:제한|한정|가능|까지|이하))?"
    rf"|최대[ \t]*{_NUM_COMMAS_RE}\s*(?:{_ALL_COUNT_UNIT_ALT})\s*(?:구매|주문|수량)?\s*(?:제한|한정|가능|까지|이하)"
    rf"|(?:선착순[ \t]+)?{_NUM_COMMAS_RE}\s*(?:{_ALL_COUNT_UNIT_ALT})\s*(?:(?:구매|주문)\s*(?:제한|한정)|까지\s*(?:구매|주문)\s*(?:제한|한정)|구매\s*가능|제한)"
    rf")",
    re.IGNORECASE,
)


def strip_purchase_limit_phrases(text: str) -> str:
    """'1인 2박스 구매 제한', '계정당 최대 2개 한정' 등 구매 수량 제한 절만 제거(괄호 내 정상 구성·개행 보존)."""
    if not text:
        return ""
    s = _PURCHASE_LIMIT_INLINE_RE.sub(" ", text)
    s = re.sub(r"\(\s*[,/·\-]+\s*", "(", s)
    s = re.sub(r"\s*[,/·\-]+\s*\)", ")", s)
    s = re.sub(r"\[\s*[,/·\-]+\s*", "[", s)
    s = re.sub(r"\s*[,/·\-]+\s*\]", "]", s)
    s = re.sub(r"\(\s*\)|\[\s*\]", " ", s)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in s.splitlines()]
    return "\n".join(ln for ln in lines if ln)


_AMBIGUOUS_OPTION_PATTERNS = (
    re.compile(r"(?:택\s*\d|택일|중\s*택|선택\s*가능|옵션\s*선택|옵션별|구성별|종류별|골라담기)"),
    re.compile(
        rf"(?<!\d)(?<!\d,)(?<!\d\.){_NUM_COMMAS_RE}(?:\.\d+)?\s*(?:{_ALL_COUNT_UNIT_ALT}|kg|g|ml|l|리터|킬로)\s*(?:또는|혹은|\bor\b)\s*{_NUM_COMMAS_RE}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?<!\d)(?<!\d,)(?<!\d\.){_NUM_COMMAS_RE}\s*(?:{_ALL_COUNT_UNIT_ALT})?\s*(?:~|/)\s*{_NUM_COMMAS_RE}\s*(?:{_ALL_COUNT_UNIT_ALT})\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?<!\d)(?<!\d,)(?<!\d\.){_NUM_COMMAS_RE}(?:\.\d+)?\s*(?:ml|l|리터)\s*(?:~|/)\s*{_NUM_COMMAS_RE}(?:\.\d+)?\s*(?:ml|l|리터)\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?<!\d)(?<!\d,)(?<!\d\.){_NUM_COMMAS_RE}(?:\.\d+)?\s*(?:kg|g|킬로)\s*(?:~|/)\s*{_NUM_COMMAS_RE}(?:\.\d+)?\s*(?:kg|g|킬로)\b",
        re.IGNORECASE,
    ),
)

_AMBIGUOUS_PRICE_RE = re.compile(
    r"\d[\d,]*\s*원\s*(?:부터|~)|최대\s*할인|체감가"
    r"|(?:적립|캐시|포인트)\s*(?:포함|후|적용\s*시?)\s*[\d,]+\s*원"
    r"|카드\s*(?:할인|청구)\s*(?:포함|적용|시)\s*[\d,]+\s*원"
)

_PAIR_NOISE_THRESHOLD_RE = re.compile(
    r"\d[\d,]*\s*(?:원|만\s*원)\s*이상(?:\s*(?:구매|주문|결제)?\s*(?:시|일\s*때)?\s*)?(?:무료배송|무배|배송비\s*무료|무료)",
    re.IGNORECASE,
)
_PAIR_NOISE_UNIT_PRICE_RE = re.compile(
    rf"(?:(?:\d+(?:\.\d+)?\s*)?(?:kg|g|ml|l|리터|킬로|{_ALL_COUNT_UNIT_ALT})\s*당"
    rf"|(?<!\d)(?:1|10|100)\s*(?:kg|g|ml|l|리터|킬로|{_ALL_COUNT_UNIT_ALT})\s*에)"
    rf"\s*(?:약\s*)?\d[\d,]*\s*원(?:\s*꼴)?",
    re.IGNORECASE,
)
_PAIR_NOISE_FORWARD_SHIP_RE = re.compile(
    rf"(?:유료배송|배송비|택배비|배송료|운송비)[ \t]*(?:은|는|이|가)?[ \t]*(?:별도[ \t]*)?[:：\+\-\(]?[ \t]*(?:{_NUM_COMMAS_RE}[ \t]*원\)?|무료|0[ \t]*원|없음|별도|착불|포함|제외|있음)",
    re.IGNORECASE,
)
_PAIR_NOISE_PAREN_REVERSE_SHIP_RE = re.compile(
    rf"[\(\[][ \t]*{_NUM_COMMAS_RE}[ \t]*원[ \t]*(?:배송비|택배비|배송료|운송비)(?:[ \t]*(?:별도|착불))?[ \t]*[\)\]]",
    re.IGNORECASE,
)
_PAIR_NOISE_REVERSE_SHIP_RE = re.compile(
    rf"{_NUM_COMMAS_RE}[ \t]*원[ \t]*(?:배송비|택배비|배송료|운송비)(?:[ \t]*(?:별도|착불))?",
    re.IGNORECASE,
)

_OPTION_PRICE_PAIR_RE = re.compile(
    rf"(?:"
    rf"(?<!\d)(?<!\d,)(?<!\d\.)(?P<wv_num>{_NUM_COMMAS_RE}(?:\.\d+)?)\s*(?P<wv_unit>kg|g|ml|l|리터|킬로)(?![a-zA-Z])"
    rf"|(?<!\d)(?<!\d,)(?<!\d\.)(?P<cnt_num>{_NUM_COMMAS_RE})\s*(?P<cnt_unit>{_ALL_COUNT_UNIT_ALT})"
    rf")"
    rf"(?!\s*당)(?!\s*(?:무료|이상|미만|배송|택배|착불))"
    rf"(?:(?:은|는|이|가|에|의|짜리|들이)?"
    rf"(?:\s*(?:기준(?:으로)?|짜리|옵션|구성|가격|판매가|할인가|특가))?"
    rf"(?:\s*(?:은|는|이|가|에))?"
    rf"\s*(?:->|=>|→|➡️?|[:：=\-(\[~])?\s*)"
    rf"(?P<price>\d{{1,3}}(?:,\d{{3}})+|\d{{4,7}})(?:\s*원|(?<=,\d{{3}})(?!\s*(?:kg|g|ml|l|리터|킬로|{_ALL_COUNT_UNIT_ALT}|원|%|명|회|점)))(?!\s*(?:할인|쿠폰|절약|적립|캐시|이상|미만))",
    re.IGNORECASE,
)


def _canon_pair_spec_key(num_s: str, unit_s: str, is_wv: bool) -> Tuple[str, str, int]:
    ul = unit_s.lower()
    if is_wv:
        val = float(num_s.replace(",", ""))
        if ul in ("kg", "킬로"):
            return f"wt:{_fmt_spec_num(val * 1000.0)}g", "wt", int(round(val * 1000))
        if ul == "g":
            return f"wt:{_fmt_spec_num(val)}g", "wt", int(round(val))
        if ul in ("l", "리터"):
            return f"vol:{_fmt_spec_num(val * 1000.0)}ml", "vol", int(round(val * 1000))
        return f"vol:{_fmt_spec_num(val)}ml", "vol", int(round(val))
    canon_u = _COUNT_UNIT_CANON.get(ul, ul)
    n = int(num_s.replace(",", ""))
    return f"cnt:{canon_u}:{n}", f"cnt_t{_unit_tier(canon_u)}", n


def _extract_option_price_pairs(text: str) -> List[Tuple[str, str, int, int]]:
    """텍스트에서 '(구성키, 단위군, 수치, 가격원)' 목록 추출 (배송비·단가·쿠폰/할인 제외)."""
    if not text:
        return []
    cleaned = strip_purchase_limit_phrases(text)
    cleaned = _PAIR_NOISE_THRESHOLD_RE.sub(" ", cleaned)
    cleaned = _PAIR_NOISE_UNIT_PRICE_RE.sub(" ", cleaned)
    cleaned = _PAIR_NOISE_FORWARD_SHIP_RE.sub(" ", cleaned)
    cleaned = _PAIR_NOISE_PAREN_REVERSE_SHIP_RE.sub(" ", cleaned)
    cleaned = _PAIR_NOISE_REVERSE_SHIP_RE.sub(" ", cleaned)
    # Track A 할인 화살표 앞 정상가(예: '40병 25,000원 -> 17,900원')는 최종 할인가와 병합
    cleaned = re.sub(rf"(?:{_NUM_COMMAS_RE}\s*원|\d{{1,3}}(?:,\d{{3}})+)\s*(?:에서|->|=>|→|~>)\s*", "", cleaned)
    pairs: List[Tuple[str, str, int, int]] = []
    for m in _OPTION_PRICE_PAIR_RE.finditer(cleaned):
        price = int(m.group("price").replace(",", ""))
        if price < 1000:
            continue
        if m.group("wv_num"):
            spec_k, fam, mag = _canon_pair_spec_key(m.group("wv_num"), m.group("wv_unit"), is_wv=True)
        else:
            spec_k, fam, mag = _canon_pair_spec_key(m.group("cnt_num"), m.group("cnt_unit"), is_wv=False)
        pairs.append((spec_k, fam, mag, price))
    return pairs


def _extract_bundle_total_t1_count(clean_title: str) -> Optional[int]:
    text, spans = _clean_title_for_unit_parse(clean_title)
    if len(_COUNT_ONLY_TOKEN_RE.findall(text)) >= 2:
        resolved = _resolve_package_count(text, spans, list(_WEIGHT_VOL_SPEC_RE.finditer(text)))
        if resolved and resolved[0] > 1 and _unit_tier(resolved[1]) == 1:
            return resolved[0]
    return None


def has_ambiguous_option_or_price(
    title: str,
    body_text: str = "",
    sale_price: int = 0,
) -> Tuple[bool, str]:
    """제목 및 본문에서 다중 옵션 선택(택1/수량별 가격 쌍/제목-본문 불일치)이나 비확정 가격 감지."""
    clean_title = strip_purchase_limit_phrases(title or "")
    clean_body = strip_purchase_limit_phrases(body_text or "")
    text = re.sub(r"\s+", " ", f"{clean_title} {clean_body}").strip()
    if not text:
        return False, ""
    if _AMBIGUOUS_PRICE_RE.search(text):
        return True, "ambiguous_price"
    for pat in _AMBIGUOUS_OPTION_PATTERNS:
        if pat.search(text):
            return True, "ambiguous_option"

    body_pairs = _extract_option_price_pairs(clean_body)
    distinct_body = {(sk, pr) for sk, _fam, _mag, pr in body_pairs}
    if len(distinct_body) >= 2:
        return True, "ambiguous_option_price_pairs"

    title_pairs = _extract_option_price_pairs(clean_title)
    distinct_title = {(sk, pr) for sk, _fam, _mag, pr in title_pairs}
    if len(distinct_title) >= 2:
        return True, "ambiguous_option_price_pairs"

    if not title_pairs and sale_price >= 1000:
        cleaned_t = re.sub(r"[\[\]\(\)]", " ", _PAREN_TOTAL_SUMMARY_RE.sub(" ", clean_title))
        for cm in _COUNT_ONLY_TOKEN_RE.finditer(cleaned_t):
            cnt = int(cm.group(1).replace(",", ""))
            if cnt >= 2:
                sk, fam, mag = _canon_pair_spec_key(cm.group(1), cm.group(2), is_wv=False)
                title_pairs.append((sk, fam, mag, int(sale_price)))
        for wm in _WEIGHT_VOL_SPEC_RE.finditer(cleaned_t):
            sk, fam, mag = _canon_pair_spec_key(wm.group(1), wm.group(2), is_wv=True)
            title_pairs.append((sk, fam, mag, int(sale_price)))

    bundle_total = _extract_bundle_total_t1_count(clean_title)
    if bundle_total is not None:
        ref_price = int(sale_price) if sale_price >= 1000 else (title_pairs[0][3] if title_pairs else 0)
        if ref_price >= 1000:
            title_pairs.append((f"cnt:total:{bundle_total}", "cnt_t1", bundle_total, ref_price))

    if body_pairs and title_pairs:
        for b_sk, b_fam, b_mag, b_pr in body_pairs:
            for t_sk, t_fam, t_mag, t_pr in title_pairs:
                if b_fam == t_fam and b_mag == t_mag and b_pr != t_pr:
                    return True, "title_body_price_conflict"
                if b_fam == t_fam and b_mag != t_mag and b_pr == t_pr:
                    return True, "title_body_option_conflict"

    return False, ""


ROCKET_FRESH_MIN_ORDER_WON = 15_000
ROCKET_FRESH_MIN_ORDER_LABEL = "로켓프레시 · 와우 15,000원 이상 무료배송"
ROCKET_FRESH_FREE_LABEL = "로켓프레시 · 와우 무료배송"
ROCKET_FRESH_CONDITIONS = frozenset({ROCKET_FRESH_MIN_ORDER_LABEL, ROCKET_FRESH_FREE_LABEL})
_COLD_CHAIN_TAG_RE = re.compile(r"[\(\[]\s*(?:냉장|냉동|신선)\s*[\)\]]")
_COLD_CHAIN_NON_FOOD_RE = re.compile(
    r"냉장고|냉동고|냉동실|냉장실|보관\s*용기|밀폐\s*용기|반찬통|정리함|바구니|보냉백|아이스팩|아이스박스|지퍼백|위생백|봉투|김치통",
    re.IGNORECASE,
)


def format_rocket_fresh_shipping_label(sale_price: int = 0) -> str:
    """쿠팡 로켓프레시 공식 조건(와우 회원, 할인 후 15,000원 이상 주문) 기준 배송 라벨 반환."""
    price = int(sale_price or 0)
    if price >= ROCKET_FRESH_MIN_ORDER_WON:
        return ROCKET_FRESH_FREE_LABEL
    return ROCKET_FRESH_MIN_ORDER_LABEL


def is_cold_chain_food_title(title: str) -> bool:
    """상품명에 쿠팡 직매입 냉장/냉동/신선 태그('(냉장)', '(냉동)')가 붙은 식품 여부."""
    t = str(title or "").strip()
    if not t or _COLD_CHAIN_NON_FOOD_RE.search(t):
        return False
    return bool(_COLD_CHAIN_TAG_RE.search(t))


def is_rocket_fresh_api_row(row: Dict[str, Any], title: str = "") -> bool:
    """쿠팡 파트너스 API 상품 행이 로켓프레시인지 판별(categoryName 또는 로켓+냉장/냉동 태그)."""
    if not isinstance(row, dict):
        return False
    cat = str(row.get("categoryName") or "").strip()
    if "로켓프레시" in cat:
        return True
    if row.get("isRocket") is True and is_cold_chain_food_title(title or str(row.get("productName") or "")):
        return True
    return False


def normalize_observed_shipping_type(
    shipping_type: str,
    shipping_fee: int = 0,
    shipping_condition: str = "",
) -> str:
    """배송 근거를 'free' | 'wow_free' | 'paid' | 'unknown'으로 엄격 정규화."""
    st = (shipping_type or "").strip().lower()
    fee = int(shipping_fee or 0)
    cond = (shipping_condition or "").strip()
    if st in ("free", "rocket_free") and fee == 0:
        return "free"
    if st == "paid" and fee > 0:
        return "paid"
    if st == "conditional" and fee == 0 and (cond in ("와우 무료배송", "로켓와우 무료배송") or cond in ROCKET_FRESH_CONDITIONS):
        return "wow_free"
    return "unknown"


_PAREN_TOTAL_SUMMARY_RE = re.compile(
    rf"\(\s*(?:총|합계|전체|약)\s*(?:{_NUM_COMMAS_RE}(?:\.\d+)?)\s*(?:kg|g|ml|l|리터|킬로|{_ALL_COUNT_UNIT_ALT})\s*\)",
    re.IGNORECASE,
)
_DUP_PAREN_COUNT_RE = re.compile(
    rf"({_NUM_COMMAS_RE})\s*({_ALL_COUNT_UNIT_ALT})\s*\(\s*\1\s*({_ALL_COUNT_UNIT_ALT})\s*\)",
    re.IGNORECASE,
)
_MODEL_CODE_SPEC_RE = re.compile(
    r"(?<![가-힣A-Za-z0-9])[A-Za-z][A-Za-z0-9]{1,12}-\d+(?:\.\d+)?\s*(?:kg|g|l|ml)(?![A-Za-z0-9가-힣])",
    re.IGNORECASE,
)
_GSM_NON_WEIGHT_RE = re.compile(
    r"복사용지|복사지|a4\s*용지|b5\s*용지|a3\s*용지|인쇄용지|프린터용지|(?:miilk|밀크)\s*용지"
    r"|물티슈|아기물티슈|유아물티슈|화장지|두루마리|키친타[월올]|핸드타[월올]"
    r"|(?:강아지|반려견|배변)[^\n]{0,16}패드|기저귀|생리대|팬티라이너|마스크팩",
    re.IGNORECASE,
)
_WEIGHT_VOL_SPEC_RE = re.compile(
    rf"(?<!\d)(?<!\d,)(?<!\d\.)({_NUM_COMMAS_RE}(?:\.\d+)?)\s*(kg|g|l|ml|리터|킬로|그램)(?=[xX]\s*\d|[^a-zA-Z]|$)",
    re.IGNORECASE,
)
_COUNT_ONLY_TOKEN_RE = re.compile(
    rf"(?<!\d)(?<!\d,)(?<!\d\.)({_NUM_COMMAS_RE})\s*({_ALL_COUNT_UNIT_ALT})(?![가-힣])",
    re.IGNORECASE,
)


def _fmt_spec_num(v: float) -> str:
    if abs(v - round(v)) < 1e-6:
        return str(int(round(v)))
    return f"{v:.3f}".rstrip("0").rstrip(".")


def _unit_tier(u: str) -> int:
    ul = (u or "").lower()
    if ul in _COUNT_UNIT_TIER2:
        return 2
    if ul in _COUNT_UNIT_TIER1:
        return 1
    return 0


def _clean_title_for_unit_parse(title: str) -> Tuple[str, List[Tuple[int, int]]]:
    s = strip_purchase_limit_phrases(title or "")
    s = _PAREN_TOTAL_SUMMARY_RE.sub(" ", s)
    s = _DUP_PAREN_COUNT_RE.sub(r"\1\2", s)
    s = _MODEL_CODE_SPEC_RE.sub(" ", s)
    paren_spans = [(m.start(), m.end()) for m in re.finditer(r"\([^\)]*\)|\[[^\]]*\]", s)]
    spaced = re.sub(r"[\[\]\(\)]", " ", s)
    return spaced, paren_spans


def _in_any_span(pos: int, spans: List[Tuple[int, int]]) -> bool:
    return any(s <= pos < e for s, e in spans)


_NON_CONSUMABLE_VOL_WT_NOISE_RE = re.compile(
    r"종이컵|일회용\s*컵|플라스틱\s*컵|아이스컵|텀블러|보온병|보냉병|물병|쉐이커|계량컵"
    r"|물약병|공병|약병|분무기|스프레이병|리필병|소분병|공용기"
    r"|밀폐\s*용기|보관\s*용기|반찬통|소분\s*용기|디스펜서|정수기"
    r"|물통|워터\s*보틀|보틀|도시락통|쿨러백|아이스\s*박스|수납\s*박스|보냉백|테이크아웃\s*컵"
    r"|주방\s*저울|전자\s*저울|저울|측정기|계량기|계량스푼|체중계|인바디"
    r"|아령|덤벨|케틀벨|원판|바벨"
    r"|쓰레기통|휴지통|분리수거함|수납함|리빙박스"
    r"|전기\s*주전자|전기\s*포트|프라이팬|냄비|웍|에어프라이어|가습기|제습기",
    re.IGNORECASE,
)
_SCALE_OR_WEIGHT_GEAR_RE = re.compile(
    r"저울|측정기|계량기|계량스푼|최대\s*측정|최대\s*무게|하중|체중계|인바디|아령|덤벨|케틀벨|원판|바벨"
    r"|악력기|운동기구|강도조절|내하중|최대\s*하중|지지\s*하중|치닝디핑|철봉"
    r"|토크\s*렌치|멀티탭|전동\s*드릴|혀\s*클리너",
    re.IGNORECASE,
)
_PREFER_100G_MEAT_RE = re.compile(
    r"통닭|닭갈비|닭가슴살|닭다리|삼겹살|목살|항정살|앞다리|뒷다리|한돈|돼지고기|소고기|한우|갈비|부채살|차돌박이|불고기|오리고기|훈제오리",
    re.IGNORECASE,
)
_PLUS_FREEBIE_RE = re.compile(r"화장솜|파우치|케이스|사은품|증정|기프트|샤프너|브러시|착화제|덤|랜덤")
_VERIFY_UNIT_LABEL_RE = re.compile(
    r"^\s*(\d+)?\s*(kg|g|ml|l|리터|킬로|그램|매|장|개|봉|병|캔|팩|롤|정|캡슐|포|알|통|마리|박스|상자|묶음|세트)\s*당\s*([\d,]+)\s*원\s*$",
    re.IGNORECASE,
)
_CAPACITY_BAG_RE = re.compile(
    r"봉투|종량제|쓰레기\s*봉지|비닐\s*봉지|지퍼\s*백|위생\s*백|롤\s*백|분리수거\s*백|진공\s*팩"
)
_TOTAL_MARK_RE = re.compile(r"(?:총(?:용량|중량|수량)?|합계|전체)\s*[:：]?\s*$")
_ICE_DESSERT_RE = re.compile(r"아이스\s*(?:크림|바)|빙과|아이스[^,]{0,16}바(?:\s|,|$)")
_MULTIPLIER_RE = re.compile(r"\s*[xX×*]\s*(\d{1,5})(?![\d가-힣a-zA-Z])")


class _UnitBasis(NamedTuple):
    """가격을 넣기 전 확정한 판매 구성. 수량, 내용량, 용기 규격을 분리한다."""
    count: int
    label: str
    family: str = ""
    total: float = 0
    capacity: str = ""


def _measurement(match: re.Match) -> Tuple[str, float]:
    unit = match[2].lower()
    value = float(match[1].replace(",", ""))
    if unit in ("kg", "킬로", "l", "리터"):
        value *= 1000
    return ("vol" if unit in ("ml", "l", "리터") else "wt", round(value, 3))


def _resolve_package_count(
    text: str, spans: List[Tuple[int, int]], specs: List[re.Match],
) -> Optional[Tuple[int, str]]:
    """규격의 앞뒤를 따로 추측하지 않고, 모든 수량 토큰을 한 번만 해석한다."""
    tokens = []
    totals = {}
    matches = list(_COUNT_ONLY_TOKEN_RE.finditer(text))
    for m in matches:
        n, unit = int(m[1].replace(",", "")), m[2]
        if not 1 <= n <= 10000:
            return None
        if _TOTAL_MARK_RE.search(text[:m.start()]):
            totals[n] = _COUNT_UNIT_CANON.get(unit, unit)
        elif n != 1:
            tokens.append((n, unit, m.start(), m.end()))
    # 숫자만 있는 배수는 규격/수량 바로 뒤에서만 인정한다. 25×35cm 등은 제외한다.
    starts = {m.start() for m in [*specs, *matches]}
    for m in [*specs, *matches]:
        bare = _MULTIPLIER_RE.match(text, m.end())
        if bare and bare.start(1) not in starts:
            factor = int(bare[1])
            if not 1 <= factor <= 10000:
                return None
            if factor > 1:
                tokens.append((factor, "", bare.start(1), bare.end()))
    for m in specs:
        prefix = re.search(r"(?<![\d.,])(\d{1,5})\s*[xX×*]\s*$", text[:m.start()])
        if prefix and int(prefix[1]) > 1:
            tokens.append((int(prefix[1]), "", prefix.start(1), prefix.end(1)))
    tokens.sort(key=lambda t: t[2])
    # '40개 (40병)'처럼 괄호에서 동일 수량을 재표기한 경우 한 번만 센다.
    unique = []
    for tok in tokens:
        if _in_any_span(tok[2], spans) and any(t[0] == tok[0] for t in unique):
            continue
        unique.append(tok)
    if len(totals) > 1 or len(unique) > 2:
        return None
    if not unique:
        return next(iter(totals.items()), (1, "개"))
    n, label, _, end = unique[0]
    if len(unique) == 2:
        n2, u2, start, _ = unique[1]
        raw_between = text[end:start]
        between = _WEIGHT_VOL_SPEC_RE.sub(" ", raw_between)
        if not re.fullmatch(r"[\s,·xX×*/-]*", between):
            return None
        has_mult_op = bool(re.search(r"[xX×*]", between))
        has_comma = "," in raw_between
        spec_measures = [_measurement(sp) for sp in specs]
        has_repeated_spec = len(spec_measures) >= 2 and len(set(spec_measures)) == 1
        c1 = _COUNT_UNIT_CANON.get(label, label)
        c2 = _COUNT_UNIT_CANON.get(u2, u2)
        strict_outer_1 = label in _STRICT_OUTER_UNITS
        strict_outer_2 = u2 in _STRICT_OUTER_UNITS
        if has_mult_op:
            if (
                (u2 in _INNER_PACK_UNITS and label in (_COUNT_UNIT_TIER2 | {"개"}))
                or (_unit_tier(u2) == 1 and _unit_tier(label) == 2)
                or (not label and u2)
            ):
                n, label = n * n2, u2
            else:
                n *= n2
        elif n == n2:
            if strict_outer_1 or strict_outer_2:
                if strict_outer_2 and (label in _INNER_PACK_UNITS or _unit_tier(label) == 1):
                    n *= n2
                elif strict_outer_1 and (u2 in _INNER_PACK_UNITS or _unit_tier(u2) == 1):
                    n, label = n * n2, u2
                else:
                    return None
            elif (
                c1 == c2
                or has_repeated_spec
                or (label == "팩" and u2 in _COUNT_UNIT_TIER1 and u2 not in ("매", "매입", "장"))
                or (u2 == "팩" and label in _COUNT_UNIT_TIER1 and label not in ("매", "매입", "장"))
                or (u2 == "개" and label in _COUNT_UNIT_TIER1 and (label not in ("매", "매입", "장") or n >= 30))
                or (label == "개" and u2 in _COUNT_UNIT_TIER1 and (u2 not in ("매", "매입", "장") or n >= 30))
            ):
                if c1 in ("개", "팩", "") and c2 not in ("개", "팩", ""):
                    label = u2
            else:
                return None
        else:
            if has_repeated_spec and has_comma and not (strict_outer_1 or strict_outer_2):
                return None
            if (label == "팩" and u2 == "개") or (u2 == "팩" and label == "개"):
                return None
            if has_comma and c1 == "개" and c2 == "개" and ((n >= 12 and n2 >= 12) or (n >= 6 and n2 > n)):
                return None
            if (
                has_comma
                and not has_mult_op
                and not (strict_outer_1 or strict_outer_2)
                and _WEIGHT_VOL_SPEC_RE.search(raw_between)
                and label in ("개입", "입")
                and u2 == "개"
            ):
                return None
            outer = _COUNT_UNIT_TIER2 | {"개"}
            first_inner = label in _INNER_PACK_UNITS and u2 in outer
            second_inner = u2 in _INNER_PACK_UNITS and label in outer
            if first_inner or (_unit_tier(label) == 1 and _unit_tier(u2) == 2):
                n *= n2
            elif second_inner or (_unit_tier(u2) == 1 and _unit_tier(label) == 2):
                n, label = n * n2, u2
            else:
                return None
    if n > 10000 or (totals and n not in totals):
        return None
    return n, _COUNT_UNIT_CANON.get(label, label) or "개"


def _resolve_plus_bundle_basis(text: str) -> Optional[_UnitBasis]:
    """'+'로 연결된 다구성 세트(예: '500g 1팩 + 500g 1팩', '2봉 + 1봉 1세트')의 총량을 합산한다."""
    parts = [p.strip() for p in re.split(r"\s*\+\s*", text or "") if p.strip()]
    if len(parts) < 2:
        return None
    quantified = sum(1 for p in parts if _WEIGHT_VOL_SPEC_RE.search(p) or _COUNT_ONLY_TOKEN_RE.search(p))
    if quantified < 2:
        return None
    if any(_PLUS_FREEBIE_RE.search(p) for p in parts[1:]):
        return None
    last = parts[-1]
    if re.search(r"[\s,]+(?:[2-9]|\d{2,})\s*(?:세트|박스|상자|묶음)\s*$", last):
        return None
    stripped_last = re.sub(r"[\s,]+1\s*(?:세트|박스|상자|묶음)\s*$", "", last).strip()
    if stripped_last and (_WEIGHT_VOL_SPEC_RE.search(stripped_last) or _COUNT_ONLY_TOKEN_RE.search(stripped_last)):
        parts[-1] = stripped_last

    parsed_parts: List[Tuple[str, float, int, str]] = []
    for part in parts:
        p_specs = list(_WEIGHT_VOL_SPEC_RE.finditer(part))
        p_cnt = _resolve_package_count(part, [], p_specs)
        if p_cnt is None:
            return None
        pn, plbl = p_cnt
        if p_specs:
            p_meas = {_measurement(m) for m in p_specs}
            if len(p_meas) != 1:
                return None
            fam, amt = next(iter(p_meas))
            if amt <= 0:
                return None
            parsed_parts.append((fam, round(amt * pn, 3), pn, plbl))
        elif _COUNT_ONLY_TOKEN_RE.search(part):
            if pn == 1 and plbl == "개":
                c_matches = list(_COUNT_ONLY_TOKEN_RE.finditer(part))
                if len(c_matches) == 1:
                    plbl = _COUNT_UNIT_CANON.get(c_matches[0].group(2), c_matches[0].group(2))
            parsed_parts.append(("", 0.0, pn, plbl))
        else:
            return None

    fams = {p[0] for p in parsed_parts}
    if fams == {"wt"} or fams == {"vol"}:
        fam = next(iter(fams))
        total_sum = round(sum(p[1] for p in parsed_parts), 3)
        return _UnitBasis(1, "개", fam, total_sum) if total_sum > 0 else None
    if fams == {""}:
        labels = {p[3] for p in parsed_parts}
        if len(labels) != 1:
            return None
        cnt_sum = sum(p[2] for p in parsed_parts)
        return _UnitBasis(cnt_sum, next(iter(labels))) if 1 < cnt_sum <= 10000 else None
    return None


def _resolve_unit_basis(title: str) -> Optional[_UnitBasis]:
    text, spans = _clean_title_for_unit_parse(title)
    if re.search(r"(?<!\d)\d+\s*\+\s*\d+(?!\d|\s*원)", text):
        return None
    if "+" in text:
        plus_basis = _resolve_plus_bundle_basis(text)
        if plus_basis is not None:
            return plus_basis
        parts_chk = [p.strip() for p in re.split(r"\s*\+\s*", text) if p.strip()]
        if len(parts_chk) >= 2 and sum(1 for p in parts_chk if _WEIGHT_VOL_SPEC_RE.search(p) or _COUNT_ONLY_TOKEN_RE.search(p)) >= 2:
            return None
    has_plus_bundle = bool(re.search(r"\s\+\s", title))
    plus_tail = ""
    if has_plus_bundle:
        head_part, plus_tail = re.split(r"\s\+\s", title, maxsplit=1)
        if not _WEIGHT_VOL_SPEC_RE.search(head_part) and _WEIGHT_VOL_SPEC_RE.search(plus_tail):
            return None
    # 배수와 개별 용량이 함께 있는지 먼저 판별한다. 총량은 다시 곱하지 않는다.
    is_gsm_item = bool(_GSM_NON_WEIGHT_RE.search(title))
    specs = list(_WEIGHT_VOL_SPEC_RE.finditer(text))
    if is_gsm_item:
        specs = [m for m in specs if _measurement(m)[0] != "wt"]
    count = _resolve_package_count(text, spans, specs)
    if count is None:
        return None
    n, label = count
    measures, totals = set(), set()
    for match in specs:
        target = totals if _TOTAL_MARK_RE.search(text[:match.start()]) else measures
        target.add(_measurement(match))
    for summary in _PAREN_TOTAL_SUMMARY_RE.finditer(title):
        if "약" in summary[0]:
            continue
        amount = _WEIGHT_VOL_SPEC_RE.search(summary[0])
        quantity = _COUNT_ONLY_TOKEN_RE.search(summary[0])
        if amount:
            meas = _measurement(amount)
            if not (is_gsm_item and meas[0] == "wt"):
                totals.add(meas)
        if quantity and int(quantity[1].replace(",", "")) != n:
            return None
    if (
        has_plus_bundle
        and measures
        and re.search(r"화장솜|파우치|케이스|사은품|증정|기프트|샤프너|브러시|착화제", plus_tail)
    ):
        return None
    if len(measures) > 1 or len(totals) > 1:
        return None

    # 포장명(예: 과자 지퍼백) 자체만으로 내용물의 중량을 지우지 않는다.
    if len({family for family, _ in measures | totals}) > 1:
        return None
    volume = next((v for family, v in measures if family == "vol"), 0)
    sheet = label in ("매", "장")
    bag = bool(_CAPACITY_BAG_RE.search(title)) and (bool(volume) or sheet or not (measures or totals))
    container = bool(_NON_CONSUMABLE_VOL_WT_NOISE_RE.search(title))
    if bag or container or (volume and sheet):
        if n <= 1 or label in _COUNT_UNIT_TIER2:
            return None
        if bag and (volume or "봉투" in title):
            if label not in ("매", "장", "개"):
                return None
            label = "매"
        capacity = f":capacity:{_fmt_spec_num(volume)}ml" if volume else ""
        return _UnitBasis(n, label, capacity=capacity)

    if not measures and not totals:
        return _UnitBasis(n, label) if n > 1 else None
    if measures:
        family, amount = next(iter(measures))
        total = round(amount * n, 3)
        if totals and (family, total) not in totals:
            return None
    else:
        family, total = next(iter(totals))
    if total <= 0:
        return None
    # 같은 숫자가 낱개 구성과 옵션 수량에 동시에 있으면 박스 총량인지 낱개 용량인지 알 수 없다.
    if n > 1 and not totals and re.search(rf"(?<!\d){n}\s*[pP]\b", text):
        return None
    return _UnitBasis(n, label, family, total)


def verify_displayed_unit_price(unit_label: str, title: str, total_price: int) -> bool:
    """표기된 단위가격(예: '100g당 621원', '개당 961원')이 제목 총량·총액과 ±2% 이내로 맞는지 검산."""
    if not unit_label or not title or not isinstance(total_price, (int, float)) or total_price < 1000:
        return False
    if _SCALE_OR_WEIGHT_GEAR_RE.search(title):
        return False
    cleaned = re.sub(r"\s*\(배송포함\)\s*$", "", str(unit_label or "")).strip()
    m = _VERIFY_UNIT_LABEL_RE.match(cleaned)
    if not m:
        return False
    unit_mult = int(m.group(1)) if m.group(1) else 1
    unit_name = m.group(2).lower()
    unit_won = int(m.group(3).replace(",", ""))
    if unit_mult <= 0 or unit_won <= 0:
        return False
    basis = _resolve_unit_basis(title)
    if basis is None:
        return False
    if unit_name in ("kg", "킬로"):
        if basis.family != "wt":
            return False
        factor = basis.total / (1000.0 * unit_mult)
    elif unit_name in ("g", "그램"):
        if basis.family != "wt":
            return False
        factor = basis.total / float(unit_mult)
    elif unit_name in ("l", "리터"):
        if basis.family != "vol":
            return False
        factor = basis.total / (1000.0 * unit_mult)
    elif unit_name == "ml":
        if basis.family != "vol":
            return False
        factor = basis.total / float(unit_mult)
    else:
        canon_u = _COUNT_UNIT_CANON.get(unit_name, unit_name)
        sheet_equiv = unit_mult == 100 and canon_u in ("장", "매") and basis.label in ("장", "매", "개")
        if canon_u != basis.label and not sheet_equiv:
            return False
        factor = basis.count / float(unit_mult)
    if factor <= 0:
        return False
    reconstructed = unit_won * factor
    tol = max(float(total_price) * 0.02, 0.6 * factor)
    return abs(reconstructed - float(total_price)) <= tol


def compute_effective_unit_metrics(
    title: str,
    total_price: int,
    body_text: str = "",
) -> Dict[str, Any]:
    """제목의 단일 구성 중량/용량/수량과 총 결제금액(배송비 포함)으로 표준 단위가격 및 구성 시그니처 계산."""
    if not title or not isinstance(total_price, (int, float)) or total_price < 1000:
        return {}

    tl = title.lower()
    if (
        classify_deal_category(title, body_text) == "it"
        or classify_broad_field(title) == "it"
        or re.search(r"\d+\s*(?:gb|tb|mah|wh|hz)\b", tl)
        or (
            re.search(r"(?:^|[\s,(/])(?:64|128|256|512)\s*g(?=$|[\s,)/])", tl)
            and re.search(r"아이폰|iphone|갤럭시|아이패드|맥북|자급제|스마트폰|태블릿|노트북|ssd|메모리|\bpro\b|프로", tl)
        )
    ):
        return {}

    if _SCALE_OR_WEIGHT_GEAR_RE.search(title):
        return {}

    is_ambig, _ = has_ambiguous_option_or_price(title, body_text, sale_price=0)
    if is_ambig:
        return {}

    basis = _resolve_unit_basis(title)
    if basis is None:
        return {}
    if basis.family:
        fam, total_spec, mult = basis.family, basis.total, basis.count
        base_val = total_spec / mult
        if mult >= 2:
            pack_lbl = basis.label
            per_pack = round(total_price / mult, 2)
            per_pack_display = f"{pack_lbl}당 {int(round(per_pack)):,}원"
            if not verify_displayed_unit_price(per_pack_display, title, int(total_price)):
                per_pack_display = ""
        else:
            pack_lbl = ""
            per_pack = None
            per_pack_display = ""

        if fam == "vol":
            per_100ml = round(total_price * 100.0 / total_spec, 2)
            if total_spec < MIN_UNIT_METRIC_SPEC_AMOUNT or not is_sane_unit_metric("per_100ml", per_100ml, total_price):
                return {}
            if total_spec >= 1000.0 and not _ICE_DESSERT_RE.search(title):
                per_1l = int(round(total_price * 1000.0 / total_spec))
                display_unit = "" if (mult == 1 and abs(total_spec - 1000.0) < 1e-6 and per_1l == int(total_price)) else f"1L당 {per_1l:,}원"
            else:
                per_100ml_int = int(round(per_100ml))
                display_unit = "" if (mult == 1 and abs(total_spec - 100.0) < 1e-6 and per_100ml_int == int(total_price)) else f"100ml당 {per_100ml_int:,}원"
            if display_unit and not verify_displayed_unit_price(display_unit, title, int(total_price)):
                return {}
            return {
                "prefer_volume": bool(_ICE_DESSERT_RE.search(title)),
                "metric_type": "per_100ml",
                "metric_value": per_100ml,
                "per_100g": None,
                "per_100ml": per_100ml,
                "per_unit": per_pack,
                "unit_count": mult if mult > 1 else None,
                "unit_label": "ml",
                "pack_unit_label": pack_lbl,
                "per_pack_display": per_pack_display,
                "display_unit": display_unit,
                "config_sig": f"vol:{_fmt_spec_num(base_val)}ml:n{mult}",
            }

        per_100g = round(total_price * 100.0 / total_spec, 2)
        if total_spec < MIN_UNIT_METRIC_SPEC_AMOUNT or not is_sane_unit_metric("per_100g", per_100g, total_price):
            return {}
        prefer_weight = bool(_PREFER_100G_MEAT_RE.search(title))
        if total_spec >= 2000.0 and not prefer_weight:
            per_1kg = int(round(total_price * 1000.0 / total_spec))
            display_unit = f"1kg당 {per_1kg:,}원"
        else:
            per_100g_int = int(round(per_100g))
            display_unit = "" if (mult == 1 and abs(total_spec - 100.0) < 1e-6 and per_100g_int == int(total_price)) else f"100g당 {per_100g_int:,}원"
        if display_unit and not verify_displayed_unit_price(display_unit, title, int(total_price)):
            return {}
        return {
            "prefer_weight": prefer_weight,
            "metric_type": "per_100g",
            "metric_value": per_100g,
            "per_100g": per_100g,
            "per_100ml": None,
            "per_unit": per_pack,
            "unit_count": mult if mult > 1 else None,
            "unit_label": "g",
            "pack_unit_label": pack_lbl,
            "per_pack_display": per_pack_display,
            "display_unit": display_unit,
            "config_sig": f"wt:{_fmt_spec_num(base_val)}g:n{mult}",
        }

    total_cnt, canon_lbl = basis.count, basis.label
    per_unit = round(total_price / total_cnt, 2)
    low_title = (title or "").lower()
    if total_cnt == 1:
        display_unit = ""
    elif canon_lbl == "매" and (basis.capacity or "봉투" in title):
        display_unit = f"1매당 {int(round(per_unit)):,}원"
    elif total_cnt >= 100 and canon_lbl in ("개", "매", "장") and any(k in low_title for k in _BAG_100_KEYWORDS):
        per_100 = int(total_price * 100 / total_cnt + 0.5)
        display_unit = f"100장당 {per_100:,}원"
    elif total_cnt >= 200 and per_unit < 30 and canon_lbl in ("매", "개") and any(k in low_title for k in _SHEET_100_KEYWORDS):
        per_100 = int(total_price * 100 / total_cnt + 0.5)
        display_unit = f"100매당 {per_100:,}원"
    else:
        display_unit = f"1{canon_lbl}당 {int(round(per_unit)):,}원"
    if display_unit and not verify_displayed_unit_price(display_unit, title, int(total_price)):
        return {}
    return {
        "metric_type": f"per_{canon_lbl}",
        "metric_value": per_unit,
        "per_100g": None,
        "per_100ml": None,
        "per_unit": per_unit,
        "unit_count": total_cnt,
        "unit_label": canon_lbl,
        "pack_unit_label": canon_lbl,
        "per_pack_display": display_unit,
        "display_unit": display_unit,
        "config_sig": f"cnt:{canon_lbl}:n{total_cnt}{basis.capacity}",
    }


def extract_config_signature(title: str, body_text: str = "") -> str:
    """제목/본문에서 단일 구성이 확정된 경우 정규화 구성 시그니처 반환."""
    res = compute_effective_unit_metrics(title, 10000, body_text=body_text)
    return str(res.get("config_sig") or "")


def is_comparable_option_key(option_key: str) -> bool:
    """옵션 ID(:vid:, :iid:) 또는 단일 구성(:cfg:)이 확정된 키인지 여부."""
    k = str(option_key or "")
    return (":vid:" in k) or (":iid:" in k) or (":cfg:" in k)


def build_option_key(
    product_id: str = "",
    item_id: str = "",
    vendor_item_id: str = "",
    title: str = "",
    url: str = "",
    body_text: str = "",
) -> str:
    """쿠팡 상품/옵션 식별자(vid > iid > 정규화 구성 시그니처 > 미확정) 기반 고유 키 생성."""
    pid = str(product_id or "").strip()
    iid = str(item_id or "").strip()
    vid = str(vendor_item_id or "").strip()

    if url:
        try:
            parsed = urlparse(url)
            if not pid:
                m_pid = re.search(r"/products/(\d+)", parsed.path or "")
                if m_pid:
                    pid = m_pid.group(1)
            qs = parse_qs(parsed.query or "")
            if not iid and qs.get("itemId"):
                iid = str(qs["itemId"][0]).strip()
            if not vid and qs.get("vendorItemId"):
                vid = str(qs["vendorItemId"][0]).strip()
        except Exception:
            pass

    if pid:
        if vid:
            return f"pid:{pid}:vid:{vid}"
        if iid:
            return f"pid:{pid}:iid:{iid}"
        cfg = extract_config_signature(title, body_text=body_text)
        if cfg:
            return f"pid:{pid}:cfg:{cfg}"
        return f"pid:{pid}:unspec"

    norm = re.sub(r"\s+", "", (title or url or "unknown").lower())
    digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]
    return f"title:{digest}"


def _now_kst(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(KST)
    if now.tzinfo is None:
        return now.replace(tzinfo=KST)
    return now.astimezone(KST)


# 원글 가격란·가격 이미지와 발행 옵션까지 대조한 과거 정정 내역이다.
# 현재 수집가 추정에는 사용하지 않는다. 당시의 날짜·출처·잘못된 금액까지 일치해야 한다.
_CONFIRMED_CORRECTIONS = (
    ("pid:188563628:vid:3081976219", "free", "2026-12-05", "arca", 1510, 15100, 27000, 1348.21, "arca_191289599"),
    ("pid:8680030286:iid:25197702923", "wow_free", "2026-12-11", "ruliweb", 9900, 1015280, 2640000, None, "ruliweb_109784"),
    ("pid:8957533803:vid:93188784266", "free", "2026-12-07", "ruliweb", 20400, 31900, 59800, None, "ruliweb_109690"),
)


def correct_historical_prices(conn, *, peer_only=False):
    for key, ship, day, source, old, price, original, metric, post in _CONFIRMED_CORRECTIONS:
        match = (key, ship, day, source, old)
        conn.execute("""
            UPDATE peer_prices SET total_price=?
            WHERE option_key=? AND shipping_type=? AND obs_date=? AND source=? AND total_price=?
        """, (price, *match))
        if peer_only:
            continue
        row = conn.execute("""
            SELECT id, orig_price, metric_value FROM price_observations
            WHERE option_key=? AND shipping_type=? AND obs_date=? AND source=? AND total_price=?
              AND sale_price=total_price AND shipping_fee=0
        """, match).fetchone()
        if not row:
            continue
        conn.execute("""
            INSERT OR IGNORE INTO price_corrections
            (observation_id, post, old_price, old_original, old_metric, confirmed_price)
            VALUES (?,?,?,?,?,?)
        """, (row[0], post, old, row[1], row[2], price))
        conn.execute("""
            UPDATE price_observations SET total_price=?, sale_price=?, orig_price=?, metric_value=?
            WHERE id=?
        """, (price, price, original, metric, row[0]))


def sanitize_historical_unit_metrics(conn) -> int:
    """과거 오염된 단위가격·버킷만 안전하게 정리하고 원 가격(total_price)은 보존한다."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS metric_corrections (
            observation_id INTEGER PRIMARY KEY,
            reason TEXT NOT NULL,
            old_metric_type TEXT NOT NULL,
            old_metric_value REAL,
            old_unit_bucket TEXT NOT NULL DEFAULT '',
            corrected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    cleaned = 0

    def _clear_metric(row_id: int, reason: str, mt: str, mv: Any, ub: str) -> None:
        nonlocal cleaned
        conn.execute(
            """
            INSERT OR IGNORE INTO metric_corrections
            (observation_id, reason, old_metric_type, old_metric_value, old_unit_bucket)
            VALUES (?, ?, ?, ?, ?)
            """,
            (row_id, reason, str(mt or ""), mv, str(ub or "")),
        )
        conn.execute(
            "UPDATE price_observations SET metric_type='', metric_value=NULL, unit_bucket='' WHERE id=?",
            (row_id,),
        )
        cleaned += 1

    # 1) 물리적·상식적 범위를 벗어난 단위가격 정리
    rows = conn.execute(
        """
        SELECT id, total_price, metric_type, metric_value, unit_bucket
        FROM price_observations
        WHERE metric_value IS NOT NULL AND metric_value > 0
        """
    ).fetchall()
    for r in rows:
        if not is_sane_unit_metric(r[2], r[3], int(r[1] or 0)):
            _clear_metric(int(r[0]), "absurd_metric_value", r[2], r[3], r[4])

    # 2) 버킷 정상 범위를 벗어난 unit_bucket 정리 (종이컵의 생수 오분류는 단가까지 함께 정리)
    rows = conn.execute(
        """
        SELECT id, metric_type, metric_value, unit_bucket
        FROM price_observations
        WHERE unit_bucket != '' AND metric_value IS NOT NULL
        """
    ).fetchall()
    for r in rows:
        rid, mt, mv, ub = int(r[0]), str(r[1] or ""), r[2], str(r[3] or "")
        if not is_valid_unit_bucket_value(ub, mt, mv):
            conn.execute(
                """
                INSERT OR IGNORE INTO metric_corrections
                (observation_id, reason, old_metric_type, old_metric_value, old_unit_bucket)
                VALUES (?, ?, ?, ?, ?)
                """,
                (rid, "oob_unit_bucket", mt, mv, ub),
            )
            if ub == "water" and mt == "per_100ml" and float(mv) > 1000.0:
                conn.execute(
                    "UPDATE price_observations SET metric_type='', metric_value=NULL, unit_bucket='' WHERE id=?",
                    (rid,),
                )
            else:
                conn.execute("UPDATE price_observations SET unit_bucket='' WHERE id=?", (rid,))
            cleaned += 1

    # 3) 동일 (option_key, metric_type) 내 추정 수량(total_price/metric_value) 1.5배+ 충돌 정리
    rows = conn.execute(
        """
        SELECT id, option_key, total_price, metric_type, metric_value, unit_bucket
        FROM price_observations
        WHERE metric_value IS NOT NULL AND metric_value > 0
        """
    ).fetchall()
    by_opt_mt: Dict[Tuple[str, str], List[Tuple[int, float, str, float, str]]] = {}
    for r in rows:
        mv = float(r[4])
        tp = int(r[2] or 0)
        if mv > 0 and tp > 0:
            key = (str(r[1]), str(r[3] or ""))
            by_opt_mt.setdefault(key, []).append((int(r[0]), tp / mv, str(r[3] or ""), mv, str(r[5] or "")))
    for group in by_opt_mt.values():
        if len(group) < 2:
            continue
        iqs = [g[1] for g in group]
        min_iq, max_iq = min(iqs), max(iqs)
        if min_iq <= 0 or (max_iq / min_iq) < 1.5:
            continue
        best_cluster_ids: set = set()
        for center in {g[1] for g in group}:
            c_ids = {g[0] for g in group if abs(g[1] - center) <= 0.20 * center}
            if len(c_ids) > len(best_cluster_ids):
                best_cluster_ids = c_ids
        if len(best_cluster_ids) >= 3 and len(best_cluster_ids) * 2 > len(group):
            for rid, _iq, mt, mv, ub in group:
                if rid not in best_cluster_ids:
                    _clear_metric(rid, "implied_qty_outlier", mt, mv, ub)
        else:
            for rid, _iq, mt, mv, ub in group:
                _clear_metric(rid, "implied_qty_conflict", mt, mv, ub)

    # 4) 종이컵·용기류 등 동일 option_key의 per_100ml(>=1000) vs 수량 단가(50개/매+) 충돌 정리
    rows = conn.execute(
        """
        SELECT id, option_key, total_price, metric_type, metric_value, unit_bucket
        FROM price_observations
        WHERE metric_value IS NOT NULL AND metric_value > 0
        """
    ).fetchall()
    by_opt: Dict[str, List[Tuple[int, int, str, float, str]]] = {}
    for r in rows:
        by_opt.setdefault(str(r[1]), []).append((int(r[0]), int(r[2] or 0), str(r[3] or ""), float(r[4]), str(r[5] or "")))
    for group in by_opt.values():
        vol_rows = [g for g in group if g[2] == "per_100ml" and g[3] >= 1000.0]
        cnt_rows = [g for g in group if g[2] in ("per_개", "per_매") and g[3] > 0 and (g[1] / g[3]) >= 50.0]
        if vol_rows and cnt_rows:
            for rid, _tp, mt, mv, ub in vol_rows:
                _clear_metric(rid, "container_vol_vs_count_conflict", mt, mv, ub)

    return cleaned


def _filter_anomalous_price_days(day_rows: List[Tuple[str, int, bool]]) -> List[Tuple[str, int]]:
    """단일측·단일일 미검증 급등/급락(>=3x) 및 실측과 2x+ 어긋나는 시드 날짜를 조회 시 격리한다."""
    if not day_rows:
        return []
    measured_prices = [p for _, p, m in day_rows if m and p > 0]
    if len(measured_prices) >= 3:
        m_med = statistics.median(measured_prices)
        rows = [
            (d, p, m)
            for d, p, m in day_rows
            if m or (m_med > 0 and p < m_med * 2.0 and p * 2.0 > m_med)
        ]
    else:
        rows = list(day_rows)

    if len(rows) >= 5:
        kept: List[Tuple[str, int]] = []
        for i, (d_i, p_i, _) in enumerate(rows):
            others = [p_j for j, (_, p_j, _) in enumerate(rows) if j != i]
            other_med = statistics.median(others)
            if other_med > 0 and (p_i >= other_med * 3.0 or p_i * 3.0 <= other_med):
                corroborated = any(
                    min(p_i, p_j) * 1.5 >= max(p_i, p_j)
                    for p_j in others
                    if p_j > 0
                )
                if not corroborated:
                    continue
            kept.append((d_i, p_i))
        if len(kept) >= 5:
            smoothed: List[Tuple[str, int]] = []
            for i, (d_i, p_i) in enumerate(kept):
                if 1 <= i <= len(kept) - 2 and p_i > 0:
                    p_prev = kept[i - 1][1]
                    p_next = kept[i + 1][1]
                    if (
                        p_prev > 0
                        and p_next > 0
                        and min(p_prev, p_next) * 1.15 >= max(p_prev, p_next)
                        and p_i < int(min(p_prev, p_next) * 0.75)
                    ):
                        corroborated_dip = any(
                            j != i and p_j > 0 and min(p_i, p_j) * 1.10 >= max(p_i, p_j)
                            for j, (_, p_j) in enumerate(kept)
                        )
                        if not corroborated_dip:
                            continue
                smoothed.append((d_i, p_i))
            return smoothed
        return kept
    return [(d, p) for d, p, _ in rows]


class PriceHistoryDB:
    """옵션별 30일 가격 관측, 기발행 최저가, 대기열, 출처 쿨다운 SQLite 저장소."""

    def __init__(self, db_path: str):
        self.db_path = os.path.abspath(db_path)
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS price_observations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    option_key TEXT NOT NULL,
                    product_id TEXT NOT NULL DEFAULT '',
                    obs_date TEXT NOT NULL,
                    shipping_type TEXT NOT NULL DEFAULT 'free',
                    total_price INTEGER NOT NULL,
                    sale_price INTEGER NOT NULL,
                    shipping_fee INTEGER NOT NULL DEFAULT 0,
                    orig_price INTEGER NOT NULL DEFAULT 0,
                    category TEXT NOT NULL DEFAULT 'general',
                    source TEXT NOT NULL DEFAULT '',
                    metric_type TEXT NOT NULL DEFAULT '',
                    metric_value REAL,
                    created_at TEXT NOT NULL,
                    UNIQUE(option_key, obs_date, shipping_type)
                );
                CREATE INDEX IF NOT EXISTS idx_obs_option_date
                    ON price_observations(option_key, obs_date DESC);
                CREATE TABLE IF NOT EXISTS verified_samples (
                    option_key TEXT NOT NULL, shipping_type TEXT NOT NULL,
                    condition TEXT NOT NULL, obs_date TEXT NOT NULL,
                    low INTEGER NOT NULL, samples INTEGER NOT NULL, last_minute INTEGER NOT NULL,
                    PRIMARY KEY(option_key, shipping_type, condition, obs_date)
                );
                CREATE TABLE IF NOT EXISTS peer_verified_samples (
                    option_key TEXT NOT NULL, shipping_type TEXT NOT NULL,
                    condition TEXT NOT NULL, obs_date TEXT NOT NULL,
                    low INTEGER NOT NULL, samples INTEGER NOT NULL,
                    PRIMARY KEY(option_key, shipping_type, condition, obs_date)
                ) WITHOUT ROWID;
                CREATE INDEX IF NOT EXISTS idx_peer_vs_date ON peer_verified_samples(obs_date);
                CREATE TABLE IF NOT EXISTS keyword_dm_history (
                    chat_id TEXT NOT NULL,
                    dedup_key TEXT NOT NULL,
                    unit_price REAL NOT NULL,
                    discount_rate INTEGER NOT NULL DEFAULT 0,
                    sent_at INTEGER NOT NULL,
                    PRIMARY KEY (chat_id, dedup_key)
                );
                CREATE TABLE IF NOT EXISTS price_corrections (
                    observation_id INTEGER PRIMARY KEY,
                    post TEXT NOT NULL,
                    old_price INTEGER NOT NULL,
                    old_original INTEGER NOT NULL,
                    old_metric REAL,
                    confirmed_price INTEGER NOT NULL,
                    corrected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                -- 상대 실행기의 30일 실측만 보관한다. 원본·재수출과 분리한다.
                CREATE TABLE IF NOT EXISTS peer_prices (
                    option_key TEXT NOT NULL,
                    shipping_type TEXT NOT NULL,
                    obs_date TEXT NOT NULL,
                    total_price INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    metric_type TEXT NOT NULL DEFAULT '',
                    metric_value REAL,
                    unit_bucket TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (option_key, shipping_type, obs_date)
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS peer_sync (
                    runner TEXT PRIMARY KEY, digest TEXT NOT NULL
                );
                CREATE VIEW IF NOT EXISTS comparison_prices AS
                    SELECT option_key, shipping_type, obs_date, total_price, source
                    FROM price_observations AS p
                    WHERE NOT EXISTS (
                        SELECT 1 FROM peer_prices r WHERE r.option_key=p.option_key
                          AND r.shipping_type=p.shipping_type AND r.obs_date=p.obs_date
                          AND (p.source IN ('chart_seed','d1_sync')
                               OR p.total_price >= r.total_price*3 OR r.total_price >= p.total_price*3)
                    )
                    UNION ALL
                    SELECT option_key, shipping_type, obs_date, total_price, source FROM peer_prices r
                    WHERE NOT EXISTS (
                        SELECT 1 FROM price_observations p WHERE p.option_key=r.option_key
                          AND p.shipping_type=r.shipping_type AND p.obs_date=r.obs_date
                          AND p.source NOT IN ('chart_seed','d1_sync')
                          AND (p.total_price >= r.total_price*3 OR r.total_price >= p.total_price*3)
                    );

                CREATE TABLE IF NOT EXISTS published_prices (
                    option_key TEXT PRIMARY KEY,
                    product_id TEXT NOT NULL DEFAULT '',
                    total_price INTEGER NOT NULL,
                    sale_price INTEGER NOT NULL,
                    track TEXT NOT NULL DEFAULT 'A',
                    published_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_published_product_time
                    ON published_prices(product_id, published_at DESC);

                -- 최신가 표는 재송출 판정용으로 유지하고 이력은 별도로 누적한다.
                CREATE TABLE IF NOT EXISTS publication_history (
                    option_key TEXT NOT NULL,
                    product_id TEXT NOT NULL,
                    total_price INTEGER NOT NULL,
                    sale_price INTEGER NOT NULL,
                    track TEXT NOT NULL,
                    published_at TEXT NOT NULL,
                    PRIMARY KEY (option_key, published_at, total_price, sale_price)
                ) WITHOUT ROWID;
                INSERT OR IGNORE INTO publication_history
                    SELECT option_key, product_id, total_price, sale_price, track, published_at
                    FROM published_prices WHERE NOT EXISTS (SELECT 1 FROM publication_history);

                CREATE TABLE IF NOT EXISTS pending_wait_deals (
                    wait_key TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    post_id TEXT NOT NULL,
                    option_key TEXT NOT NULL,
                    url TEXT NOT NULL,
                    title TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'general',
                    reason TEXT NOT NULL DEFAULT '',
                    first_seen_at TEXT NOT NULL,
                    last_checked_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    recheck_count INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS source_cooldowns (
                    source TEXT PRIMARY KEY,
                    status_code INTEGER NOT NULL,
                    cooldown_until TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS source_poll_state (
                    source TEXT PRIMARY KEY,
                    last_polled_at TEXT NOT NULL,
                    next_allowed_at TEXT NOT NULL,
                    ok_runs INTEGER NOT NULL DEFAULT 0,
                    fail_runs INTEGER NOT NULL DEFAULT 0,
                    block_events INTEGER NOT NULL DEFAULT 0,
                    blocked_since TEXT NOT NULL DEFAULT '',
                    last_status INTEGER NOT NULL DEFAULT 0,
                    empty_streak INTEGER NOT NULL DEFAULT 0,
                    stale_streak INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tracked_watchlist (
                    option_key TEXT PRIMARY KEY,
                    product_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    search_query TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'general',
                    shipping_type TEXT NOT NULL DEFAULT 'wow_free',
                    source TEXT NOT NULL DEFAULT '',
                    priority INTEGER NOT NULL DEFAULT 0,
                    last_price INTEGER NOT NULL DEFAULT 0,
                    last_checked_at TEXT NOT NULL DEFAULT '',
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_watchlist_due
                    ON tracked_watchlist(priority DESC, last_checked_at ASC);

                CREATE TABLE IF NOT EXISTS category_rank_history (
                    category_id INTEGER NOT NULL,
                    option_key TEXT NOT NULL,
                    product_id TEXT NOT NULL DEFAULT '',
                    rank INTEGER NOT NULL,
                    price INTEGER NOT NULL DEFAULT 0,
                    observed_at TEXT NOT NULL,
                    PRIMARY KEY(category_id, option_key)
                );
                CREATE INDEX IF NOT EXISTS idx_rank_hist_obs
                    ON category_rank_history(observed_at);
                """
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS db_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '')"
            )
            obs_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(price_observations)").fetchall()}
            correct_historical_prices(conn)
            if "unit_bucket" not in obs_cols:
                conn.execute("ALTER TABLE price_observations ADD COLUMN unit_bucket TEXT NOT NULL DEFAULT ''")
            obs_sig_row = conn.execute(
                "SELECT COALESCE(MAX(id), 0), COUNT(*) FROM price_observations"
            ).fetchone()
            obs_sig = f"{int(obs_sig_row[0] or 0)}:{int(obs_sig_row[1] or 0)}"
            meta_row = conn.execute(
                "SELECT value FROM db_meta WHERE key = 'last_sanitized_obs_sig'"
            ).fetchone()
            if not meta_row or str(meta_row[0] or "") != obs_sig:
                sanitize_historical_unit_metrics(conn)
                conn.execute(
                    "INSERT OR REPLACE INTO db_meta (key, value) VALUES ('last_sanitized_obs_sig', ?)",
                    (obs_sig,),
                )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_obs_date
                    ON price_observations(obs_date)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_obs_unit_bucket
                    ON price_observations(unit_bucket, metric_type, obs_date DESC)
                """
            )
            rank_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(category_rank_history)").fetchall()}
            if "first_observed_at" not in rank_cols:
                conn.execute("ALTER TABLE category_rank_history ADD COLUMN first_observed_at TEXT NOT NULL DEFAULT ''")
            peer_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(peer_prices)").fetchall()}
            for col_name, col_def in (
                ("metric_type", "TEXT NOT NULL DEFAULT ''"),
                ("metric_value", "REAL"),
                ("unit_bucket", "TEXT NOT NULL DEFAULT ''"),
            ):
                if col_name not in peer_cols:
                    try:
                        conn.execute(f"ALTER TABLE peer_prices ADD COLUMN {col_name} {col_def}")
                    except sqlite3.OperationalError:
                        pass
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_peer_date
                    ON peer_prices(obs_date)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_peer_unit_bucket
                    ON peer_prices(unit_bucket, metric_type, obs_date DESC)
                """
            )
            poll_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(source_poll_state)").fetchall()}
            for col_name, col_def in (
                ("empty_streak", "INTEGER NOT NULL DEFAULT 0"),
                ("stale_streak", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if col_name not in poll_cols:
                    try:
                        conn.execute(f"ALTER TABLE source_poll_state ADD COLUMN {col_name} {col_def}")
                    except sqlite3.OperationalError:
                        pass
            wait_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(pending_wait_deals)").fetchall()}
            for col_name, col_def in (
                ("product_id", "TEXT NOT NULL DEFAULT ''"),
                ("first_votes", "INTEGER NOT NULL DEFAULT 0"),
                ("first_comments", "INTEGER NOT NULL DEFAULT 0"),
                ("last_votes", "INTEGER NOT NULL DEFAULT 0"),
                ("last_comments", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if col_name not in wait_cols:
                    try:
                        conn.execute(f"ALTER TABLE pending_wait_deals ADD COLUMN {col_name} {col_def}")
                    except sqlite3.OperationalError:
                        pass
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS community_sightings (
                    product_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    post_id TEXT NOT NULL DEFAULT '',
                    option_key TEXT NOT NULL DEFAULT '',
                    sale_price INTEGER NOT NULL DEFAULT 0,
                    votes INTEGER NOT NULL DEFAULT 0,
                    comments INTEGER NOT NULL DEFAULT 0,
                    downvotes INTEGER NOT NULL DEFAULT 0,
                    first_seen_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(product_id, source)
                );
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_comm_sightings_updated
                    ON community_sightings(updated_at DESC)
                """
            )

    def record_observation(
        self,
        option_key: str,
        product_id: str,
        total_price: int,
        sale_price: int,
        shipping_fee: int = 0,
        orig_price: int = 0,
        shipping_type: str = "unknown",
        category: str = "general",
        source: str = "",
        metric_type: str = "",
        metric_value: Optional[float] = None,
        unit_bucket: str = "",
        obs_date: Optional[str] = None,
        now: Optional[datetime] = None,
        price_condition: str = "",
    ) -> None:
        stype = (shipping_type or "").strip().lower()
        if not is_comparable_option_key(option_key) or stype not in ("free", "paid", "wow_free"):
            return
        if total_price <= 0 or sale_price <= 0:
            return
        dt = _now_kst(now)
        day_str = obs_date or dt.strftime("%Y-%m-%d")
        clean_mt = str(metric_type or "").strip()
        clean_mv: Optional[float] = metric_value
        clean_ub = str(unit_bucket or "").strip()
        if clean_mv is not None:
            if not is_sane_unit_metric(clean_mt, clean_mv, int(total_price)):
                clean_mt = ""
                clean_mv = None
                clean_ub = ""
            elif clean_ub and not is_valid_unit_bucket_value(clean_ub, clean_mt, clean_mv):
                clean_ub = ""
        with self._connect() as conn:
            if (source not in ("d1_sync", "chart_seed") and total_price >= 1000
                    and total_price == sale_price + int(shipping_fee or 0) and shipping_fee >= 0):
                conn.execute("""
                    INSERT INTO verified_samples VALUES (?, ?, ?, ?, ?, 1, ?)
                    ON CONFLICT(option_key,shipping_type,condition,obs_date) DO UPDATE SET
                        low=MIN(low,excluded.low),
                        samples=samples+(excluded.last_minute>last_minute),
                        last_minute=MAX(last_minute,excluded.last_minute)
                """, (option_key, stype, str(price_condition or ""), day_str,
                      int(total_price), int(dt.timestamp() // 60)))
            if clean_mv is not None and clean_mt:
                prior_rows = conn.execute(
                    """
                    SELECT total_price, metric_value
                    FROM price_observations
                    WHERE option_key = ?
                      AND metric_type = ?
                      AND obs_date != ?
                      AND metric_value IS NOT NULL
                      AND metric_value > 0
                    """,
                    (option_key, clean_mt, day_str),
                ).fetchall()
                if len(prior_rows) >= 2:
                    prior_iqs = [
                        int(r["total_price"]) / float(r["metric_value"])
                        for r in prior_rows
                        if int(r["total_price"] or 0) > 0 and float(r["metric_value"] or 0) > 0
                    ]
                    if len(prior_iqs) >= 2:
                        med_iq = statistics.median(prior_iqs)
                        new_iq = int(total_price) / float(clean_mv)
                        if med_iq > 0 and max(new_iq, med_iq) / min(new_iq, med_iq) >= 1.5:
                            clean_mt = ""
                            clean_mv = None
                            clean_ub = ""
            conn.execute(
                """
                INSERT INTO price_observations (
                    option_key, product_id, obs_date, shipping_type,
                    total_price, sale_price, shipping_fee, orig_price,
                    category, source, metric_type, metric_value, unit_bucket, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(option_key, obs_date, shipping_type) DO UPDATE SET
                    product_id = excluded.product_id,
                    total_price = excluded.total_price,
                    sale_price = excluded.sale_price,
                    shipping_fee = excluded.shipping_fee,
                    source = excluded.source,
                    created_at = excluded.created_at,
                    orig_price = MAX(price_observations.orig_price, excluded.orig_price),
                    metric_type = excluded.metric_type,
                    metric_value = excluded.metric_value,
                    unit_bucket = excluded.unit_bucket
                WHERE (price_observations.source IN ('chart_seed','d1_sync')
                       AND excluded.source NOT IN ('chart_seed','d1_sync'))
                   OR ((price_observations.source IN ('chart_seed','d1_sync')) =
                       (excluded.source IN ('chart_seed','d1_sync'))
                       AND excluded.total_price <= price_observations.total_price)
                """,
                (
                    option_key,
                    str(product_id or ""),
                    day_str,
                    stype,
                    int(total_price),
                    int(sale_price),
                    int(shipping_fee or 0),
                    int(orig_price or 0),
                    category or "general",
                    source or "",
                    clean_mt,
                    clean_mv,
                    clean_ub,
                    dt.isoformat(),
                ),
            )

    def get_unit_bucket_stats(
        self,
        unit_bucket: str,
        metric_type: str,
        *,
        days: int = 30,
        min_samples: int = 15,
        exclude_option_key: str = "",
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """동종 표준 생필품 버킷의 최근 30일 단위가격 분위수(P10/P25/P50)를 반환한다."""
        b = str(unit_bucket or "").strip()
        mt = str(metric_type or "").strip()
        if not b or not mt:
            return None
        dt = _now_kst(now)
        since_date = (dt - timedelta(days=max(7, int(days or 30)))).strftime("%Y-%m-%d")
        with self._connect() as conn:
            obs_rows = conn.execute(
                """
                SELECT option_key, obs_date, metric_value, total_price, source
                FROM price_observations
                WHERE unit_bucket = ?
                  AND metric_type = ?
                  AND obs_date >= ?
                  AND shipping_type IN ('free', 'wow_free')
                  AND option_key NOT LIKE 'toss:%'
                  AND metric_value IS NOT NULL
                  AND metric_value > 0
                """,
                (b, mt, since_date),
            ).fetchall()
            peer_rows = conn.execute(
                """
                SELECT option_key, obs_date, metric_value, total_price, source
                FROM peer_prices
                WHERE unit_bucket = ?
                  AND metric_type = ?
                  AND obs_date >= ?
                  AND shipping_type IN ('free', 'wow_free')
                  AND option_key NOT LIKE 'toss:%'
                  AND metric_value IS NOT NULL
                  AND metric_value > 0
                """,
                (b, mt, since_date),
            ).fetchall()
        # (option_key, obs_date) 기준 중복 제거: 실측 로컬 행 우선, 시드/D1행은 peer 실측 우선
        dedup_by_opt_day: Dict[Tuple[str, str], float] = {}
        local_measured_keys: set = set()
        for is_peer, rows in ((False, obs_rows), (True, peer_rows)):
            for r in rows:
                ok_k = str(r["option_key"] or "")
                if exclude_option_key and ok_k == exclude_option_key:
                    continue
                mv_raw = r["metric_value"]
                if mv_raw is None:
                    continue
                mv = float(mv_raw)
                if mv <= 0:
                    continue
                if not is_valid_unit_bucket_value(b, mt, mv):
                    continue
                if not is_sane_unit_metric(mt, mv, int(r["total_price"] or 0)):
                    continue
                day_s = str(r["obs_date"] or "")
                od_key = (ok_k, day_s)
                src = str(r["source"] or "")
                if not is_peer:
                    prev = dedup_by_opt_day.get(od_key)
                    if prev is None or mv < prev:
                        dedup_by_opt_day[od_key] = mv
                    if src not in ("chart_seed", "d1_sync"):
                        local_measured_keys.add(od_key)
                else:
                    if od_key in local_measured_keys:
                        continue
                    prev = dedup_by_opt_day.get(od_key)
                    if prev is None or mv < prev:
                        dedup_by_opt_day[od_key] = mv
        best_by_opt: Dict[str, float] = {}
        for (ok_k, _day_s), mv in dedup_by_opt_day.items():
            prev_best = best_by_opt.get(ok_k)
            if prev_best is None or mv < prev_best:
                best_by_opt[ok_k] = mv
        vals = sorted(best_by_opt.values())
        if len(vals) < max(3, int(min_samples or 15)):
            return None
        n = len(vals)
        p10 = vals[max(0, min(n - 1, int(n * 0.10)))]
        p25 = vals[max(0, min(n - 1, int(n * 0.25)))]
        p50 = float(statistics.median(vals))
        return {
            "sample_count": n,
            "p10": round(p10, 4),
            "p25": round(p25, 4),
            "p50": round(p50, 4),
        }

    def record_and_detect_rank_surge(
        self,
        category_id: int,
        option_key: str,
        product_id: str,
        rank: int,
        price: int,
        *,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """카테고리 베스트 순위를 기록하고 신규 진입·순위 급등(rank_delta)을 반환한다."""
        cid = int(category_id or 0)
        ok_key = str(option_key or "").strip()
        cur_rank = max(1, int(rank or 1))
        if cid <= 0 or not ok_key:
            return {"is_new_entry": False, "prev_rank": None, "rank_delta": 0, "has_category_history": False}
        dt = _now_kst(now)
        now_iso = dt.isoformat()
        prior_cutoff = (dt - timedelta(minutes=5)).isoformat()
        with self._connect() as conn:
            cat_seen = conn.execute(
                "SELECT 1 FROM category_rank_history WHERE category_id = ? AND COALESCE(NULLIF(first_observed_at, ''), observed_at) <= ? LIMIT 1",
                (cid, prior_cutoff),
            ).fetchone()
            prev = conn.execute(
                "SELECT rank, price, observed_at FROM category_rank_history WHERE category_id = ? AND option_key = ?",
                (cid, ok_key),
            ).fetchone()
            conn.execute(
                """
                INSERT INTO category_rank_history (category_id, option_key, product_id, rank, price, observed_at, first_observed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(category_id, option_key) DO UPDATE SET
                    product_id = excluded.product_id,
                    rank = excluded.rank,
                    price = excluded.price,
                    observed_at = excluded.observed_at,
                    first_observed_at = CASE
                        WHEN category_rank_history.first_observed_at != '' THEN category_rank_history.first_observed_at
                        WHEN category_rank_history.observed_at != '' THEN category_rank_history.observed_at
                        ELSE excluded.first_observed_at
                    END
                """,
                (cid, ok_key, str(product_id or ""), cur_rank, max(0, int(price or 0)), now_iso, now_iso),
            )
        has_cat_hist = cat_seen is not None
        if prev is None:
            return {
                "is_new_entry": True,
                "prev_rank": None,
                "rank_delta": (100 - cur_rank if cur_rank <= 100 else 0) if has_cat_hist else 0,
                "has_category_history": has_cat_hist,
            }
        prev_rank = int(prev["rank"] or cur_rank)
        return {
            "is_new_entry": False,
            "prev_rank": prev_rank,
            "rank_delta": prev_rank - cur_rank,
            "has_category_history": has_cat_hist,
        }

    def lookup_recent_option_for_product(
        self,
        product_id: str,
        *,
        days: int = 30,
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, str]]:
        """최근 관측된 상품(product_id)의 확정 옵션키(pid:vid 또는 pid:iid)와 배송 조건을 반환한다."""
        pid = str(product_id or "").strip()
        if not pid.isdigit():
            return None
        dt = _now_kst(now)
        since_date = (dt - timedelta(days=max(1, int(days or 30)))).strftime("%Y-%m-%d")
        prefix = f"pid:{pid}:"
        pat_vid = re.compile(rf"^pid:{re.escape(pid)}:vid:([1-9]\d*)$")
        pat_iid = re.compile(rf"^pid:{re.escape(pid)}:iid:([1-9]\d*)$")
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT option_key, shipping_type, obs_date, 1 AS prio
                FROM price_observations
                WHERE product_id = ? AND obs_date >= ? AND option_key LIKE ?
                UNION ALL
                SELECT option_key, shipping_type, obs_date, 2 AS prio
                FROM peer_prices
                WHERE obs_date >= ? AND option_key >= ? AND option_key < ?
                ORDER BY obs_date DESC, prio ASC
                LIMIT 20
                """,
                (pid, since_date, f"{prefix}%", since_date, prefix, f"pid:{pid};"),
            ).fetchall()
        iid_hit: Optional[Dict[str, str]] = None
        for r in rows:
            ok = str(r["option_key"] or "").strip()
            st = str(r["shipping_type"] or "").strip().lower()
            m_v = pat_vid.fullmatch(ok)
            if m_v:
                return {"option_key": ok, "product_id": pid, "vendor_item_id": m_v.group(1), "item_id": "", "shipping_type": st}
            m_i = pat_iid.fullmatch(ok)
            if m_i and iid_hit is None:
                iid_hit = {"option_key": ok, "product_id": pid, "vendor_item_id": "", "item_id": m_i.group(1), "shipping_type": st}
        return iid_hit

    def get_observed_baseline(
        self,
        option_key: str,
        shipping_type: Optional[str] = None,
        days: int = 30,
        min_days: int = 5,
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        stype = (shipping_type or "").strip().lower()
        if not is_comparable_option_key(option_key) or stype not in ("free", "paid", "wow_free"):
            return None
        dt = _now_kst(now)
        since_date = (dt - timedelta(days=days)).strftime("%Y-%m-%d")

        query = """
            SELECT obs_date,
                   MIN(CASE WHEN source NOT IN ('chart_seed', 'd1_sync') THEN total_price END) AS measured_low,
                   MIN(total_price) AS any_low,
                   COUNT(*) AS row_cnt
            FROM comparison_prices
            WHERE option_key = ? AND obs_date >= ? AND shipping_type = ?
            GROUP BY obs_date ORDER BY obs_date DESC
        """
        params: List[Any] = [option_key, since_date, stype]

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
            po_row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM price_observations
                WHERE option_key = ? AND obs_date >= ? AND shipping_type = ?
                """,
                (option_key, since_date, stype),
            ).fetchone()
            vs_rows = conn.execute(
                """
                SELECT obs_date, condition, samples
                FROM verified_samples
                WHERE option_key = ? AND obs_date >= ? AND shipping_type = ?
                UNION ALL
                SELECT obs_date, condition, samples
                FROM peer_verified_samples
                WHERE option_key = ? AND obs_date >= ? AND shipping_type = ?
                """,
                (option_key, since_date, stype, option_key, since_date, stype),
            ).fetchall()

        vs_merged: Dict[Tuple[str, str], int] = {}
        for vr in vs_rows:
            vk = (str(vr["obs_date"]), str(vr["condition"] or ""))
            vc = int(vr["samples"] or 0)
            if vc > vs_merged.get(vk, 0):
                vs_merged[vk] = vc
        vs_cnt = sum(vs_merged.values())

        day_rows: List[Tuple[str, int, bool]] = []
        day_cnt_map: Dict[str, int] = {}
        for r in rows:
            d_str = str(r["obs_date"])
            day_cnt_map[d_str] = int(r["row_cnt"] or 0)
            m_low = r["measured_low"]
            a_low = r["any_low"]
            if m_low is not None and int(m_low) > 0:
                day_rows.append((d_str, int(m_low), True))
            elif a_low is not None and int(a_low) > 0:
                day_rows.append((d_str, int(a_low), False))
        filtered = _filter_anomalous_price_days(day_rows)
        prices = [p for _, p in filtered if p > 0]
        if len(prices) < min_days:
            return None

        cp_cnt = sum(day_cnt_map.get(d, 0) for d, p in filtered if p > 0)
        po_cnt = int(po_row["cnt"] or 0) if po_row else 0
        med = int(round(statistics.median(prices)))
        return {
            "median_price": med,
            "distinct_days": len(prices),
            "sample_count": max(cp_cnt, po_cnt, vs_cnt),
            "min_price": min(prices),
            "max_price": max(prices),
        }

    def get_prior_price_stats(
        self,
        option_key: str,
        shipping_type: Any = None,
        days: int = 30,
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """오늘 이전(obs_date < today) 동일 옵션·배송 조건의 직전 관측가·중앙값 통계 반환."""
        if isinstance(shipping_type, (tuple, list, set)):
            stypes = [str(s or "").strip().lower() for s in shipping_type]
        else:
            stypes = [str(shipping_type or "").strip().lower()]
        stypes = [s for s in dict.fromkeys(stypes) if s]
        if (
            not is_comparable_option_key(option_key)
            or not stypes
            or any(s not in ("free", "paid", "wow_free") for s in stypes)
        ):
            return None
        dt = _now_kst(now)
        today_date = dt.strftime("%Y-%m-%d")
        since_date = (dt - timedelta(days=days)).strftime("%Y-%m-%d")
        placeholders = ", ".join("?" for _ in stypes)

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT obs_date,
                       MIN(CASE WHEN source NOT IN ('chart_seed', 'd1_sync') THEN total_price END) AS measured_low,
                       MIN(total_price) AS any_low,
                       COUNT(*) AS row_cnt
                FROM comparison_prices
                WHERE option_key = ? AND obs_date >= ? AND obs_date < ? AND shipping_type IN ({placeholders})
                GROUP BY obs_date
                ORDER BY obs_date DESC
                """,
                (option_key, since_date, today_date, *stypes),
            ).fetchall()
            po_row = conn.execute(
                f"""
                SELECT COUNT(*) AS cnt
                FROM price_observations
                WHERE option_key = ? AND obs_date >= ? AND obs_date < ? AND shipping_type IN ({placeholders})
                """,
                (option_key, since_date, today_date, *stypes),
            ).fetchone()
            vs_rows = conn.execute(
                f"""
                SELECT obs_date, condition, samples
                FROM verified_samples
                WHERE option_key = ? AND obs_date >= ? AND obs_date < ? AND shipping_type IN ({placeholders})
                UNION ALL
                SELECT obs_date, condition, samples
                FROM peer_verified_samples
                WHERE option_key = ? AND obs_date >= ? AND obs_date < ? AND shipping_type IN ({placeholders})
                """,
                (option_key, since_date, today_date, *stypes, option_key, since_date, today_date, *stypes),
            ).fetchall()

        vs_merged: Dict[Tuple[str, str], int] = {}
        for vr in vs_rows:
            vk = (str(vr["obs_date"]), str(vr["condition"] or ""))
            vc = int(vr["samples"] or 0)
            if vc > vs_merged.get(vk, 0):
                vs_merged[vk] = vc
        vs_cnt = sum(vs_merged.values())

        day_rows: List[Tuple[str, int, bool]] = []
        day_cnt_map: Dict[str, int] = {}
        for r in rows:
            d_str = str(r["obs_date"])
            day_cnt_map[d_str] = int(r["row_cnt"] or 0)
            m_low = r["measured_low"]
            a_low = r["any_low"]
            if m_low is not None and int(m_low) > 0:
                day_rows.append((d_str, int(m_low), True))
            elif a_low is not None and int(a_low) > 0:
                day_rows.append((d_str, int(a_low), False))
        valid_rows = _filter_anomalous_price_days(day_rows)
        if not valid_rows:
            return None
        prices = [p for _, p in valid_rows]
        cp_cnt = sum(day_cnt_map.get(d, 0) for d, _ in valid_rows)
        po_cnt = int(po_row["cnt"] or 0) if po_row else 0
        return {
            "prev_date": valid_rows[0][0],
            "prev_price": valid_rows[0][1],
            "median_price": int(round(statistics.median(prices))),
            "min_price": min(prices),
            "max_price": max(prices),
            "distinct_days": len(prices),
            "sample_count": max(cp_cnt, po_cnt, vs_cnt),
        }

    def get_option_price_series(
        self,
        option_key: str,
        shipping_type: Any = None,
        days: int = 30,
        now: Optional[datetime] = None,
        *,
        measured_only: bool = False,
    ) -> List[Tuple[str, int]]:
        """동일 옵션의 최근 N일 일자별 최저 관측가 시계열([(YYYY-MM-DD, price), ...])을 오름차순 반환."""
        if not is_comparable_option_key(option_key):
            return []
        stypes: List[str] = []
        if shipping_type is not None:
            raw_types = shipping_type if isinstance(shipping_type, (tuple, list, set)) else [shipping_type]
            stypes = [
                s
                for s in dict.fromkeys(str(x or "").strip().lower() for x in raw_types)
                if s in ("free", "paid", "wow_free")
            ]
        dt = _now_kst(now)
        since_date = (dt - timedelta(days=max(1, int(days or 30)))).strftime("%Y-%m-%d")
        if measured_only and not stypes:
            return []
        # 외부 요약값으로 채운 가상 날짜와 단가 비교용 동기화 표본은 실측 이력이 아니다.
        measured_sql = "AND source NOT IN ('chart_seed', 'd1_sync')" if measured_only else ""
        with self._connect() as conn:
            if stypes:
                placeholders = ", ".join("?" for _ in stypes)
                rows = conn.execute(
                    f"""
                    SELECT obs_date,
                           MIN(CASE WHEN source NOT IN ('chart_seed', 'd1_sync') THEN total_price END) AS measured_low,
                           MIN(total_price) AS any_low
                    FROM comparison_prices
                    WHERE option_key = ? AND obs_date >= ? AND shipping_type IN ({placeholders})
                    {measured_sql}
                    GROUP BY obs_date
                    ORDER BY obs_date ASC
                    """,
                    (option_key, since_date, *stypes),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT obs_date,
                           MIN(CASE WHEN source NOT IN ('chart_seed', 'd1_sync') THEN total_price END) AS measured_low,
                           MIN(total_price) AS any_low
                    FROM comparison_prices
                    WHERE option_key = ? AND obs_date >= ?
                    GROUP BY obs_date
                    ORDER BY obs_date ASC
                    """,
                    (option_key, since_date),
                ).fetchall()
        day_rows: List[Tuple[str, int, bool]] = []
        for r in rows:
            m_low = r["measured_low"]
            a_low = r["any_low"]
            if m_low is not None and int(m_low) >= 1000:
                day_rows.append((str(r["obs_date"]), int(m_low), True))
            elif a_low is not None and int(a_low) >= 1000:
                day_rows.append((str(r["obs_date"]), int(a_low), False))
        return _filter_anomalous_price_days(day_rows)

    def get_price_rarity(
        self,
        option_key: str,
        shipping_type: Any,
        current_price: int,
        *,
        days: int = 90,
        min_days: int = 14,
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """최근 N일 실측 이력(당일 제외) 대비 현재가의 희소성 요약을 반환한다."""
        if not is_comparable_option_key(option_key) or not current_price or int(current_price) < 1000:
            return None
        cur_p = int(current_price)
        dt = _now_kst(now)
        today_str = dt.strftime("%Y-%m-%d")
        series = self.get_option_price_series(
            option_key,
            shipping_type=shipping_type,
            days=days,
            now=dt,
            measured_only=True,
        )
        prior = [(d, p) for d, p in series if d < today_str and p >= 1000]
        if len(prior) < max(1, int(min_days or 14)):
            return None
        prices = [p for _, p in prior]
        min_p = min(prices)
        med_p = int(statistics.median(prices))
        obs_days = len(prices)
        days_at_or_below = sum(1 for p in prices if p <= int(cur_p * 1.02))
        is_window_low = cur_p <= min_p
        rarity_label = ""
        if cur_p <= int(med_p * 0.90):
            if is_window_low and days_at_or_below == 0:
                rarity_label = f"최근 {days}일({obs_days}일 관측) 중 처음 나온 최저가"
            elif days_at_or_below <= 2:
                rarity_label = f"최근 {days}일({obs_days}일 관측) 중 단 {days_at_or_below + 1}번만 나온 가격"
            elif is_window_low:
                rarity_label = f"최근 {days}일({obs_days}일 관측) 최저가"
        return {
            "window_days": int(days),
            "observed_days": obs_days,
            "min_price": min_p,
            "median_price": med_p,
            "days_at_or_below": days_at_or_below,
            "is_90d_low": is_window_low,
            "rarity_label": rarity_label,
        }

    def upsert_tracked_item(
        self,
        option_key: str,
        product_id: str,
        title: str,
        search_query: str,
        *,
        category: str = "general",
        shipping_type: str = "wow_free",
        source: str = "",
        priority: int = 0,
        last_price: int = 0,
        ttl_days: int = 14,
        max_items: int = 40,
        now: Optional[datetime] = None,
    ) -> bool:
        """랭킹 밖 재조회 대상 옵션(최대 max_items개, TTL 14일)을 추적 목록에 등록/갱신."""
        ok_key = str(option_key or "").strip()
        q = " ".join(str(search_query or "").split()).strip()
        if not is_comparable_option_key(ok_key) or not q:
            return False
        dt = _now_kst(now)
        exp_iso = (dt + timedelta(days=max(1, int(ttl_days or 14)))).isoformat()
        now_iso = dt.isoformat()
        stype = (shipping_type or "wow_free").strip().lower()
        with self._connect() as conn:
            # 만료된 옵션을 다시 발견하면 과거 우선순위와 마지막 조회 시각을 승계하지 않는다.
            conn.execute("DELETE FROM tracked_watchlist WHERE expires_at <= ?", (now_iso,))
            conn.execute(
                """
                INSERT INTO tracked_watchlist (
                    option_key, product_id, title, search_query, category,
                    shipping_type, source, priority, last_price, last_checked_at,
                    expires_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?)
                ON CONFLICT(option_key) DO UPDATE SET
                    product_id = CASE WHEN excluded.product_id != '' THEN excluded.product_id ELSE tracked_watchlist.product_id END,
                    title = CASE WHEN excluded.title != '' THEN excluded.title ELSE tracked_watchlist.title END,
                    search_query = CASE WHEN excluded.priority >= tracked_watchlist.priority
                                        THEN excluded.search_query ELSE tracked_watchlist.search_query END,
                    category = excluded.category,
                    shipping_type = excluded.shipping_type,
                    source = CASE WHEN excluded.priority >= tracked_watchlist.priority AND excluded.source != ''
                                  THEN excluded.source ELSE tracked_watchlist.source END,
                    priority = MAX(tracked_watchlist.priority, excluded.priority),
                    last_price = CASE WHEN excluded.last_price > 0 THEN excluded.last_price ELSE tracked_watchlist.last_price END,
                    expires_at = CASE WHEN excluded.priority < tracked_watchlist.priority THEN tracked_watchlist.expires_at
                                      ELSE MAX(tracked_watchlist.expires_at, excluded.expires_at) END
                """,
                (
                    ok_key,
                    str(product_id or ""),
                    str(title or "")[:120],
                    q[:60],
                    str(category or "general"),
                    stype,
                    str(source or ""),
                    int(priority or 0),
                    max(0, int(last_price or 0)),
                    exp_iso,
                    now_iso,
                ),
            )
            cap = max(1, int(max_items or 40))
            cnt_row = conn.execute("SELECT COUNT(*) AS c FROM tracked_watchlist").fetchone()
            total = int(cnt_row["c"] if cnt_row else 0)
            if total > cap:
                excess = total - cap
                conn.execute(
                    """
                    DELETE FROM tracked_watchlist
                    WHERE option_key IN (
                        SELECT option_key FROM tracked_watchlist
                        ORDER BY priority ASC, created_at ASC
                        LIMIT ?
                    )
                    """,
                    (excess,),
                )
        return True

    def has_priority_tracked_product(
        self,
        product_id: str,
        min_priority: int = 8,
        now: Optional[datetime] = None,
    ) -> bool:
        pid = str(product_id or "").strip()
        if not pid:
            return False
        now_iso = _now_kst(now).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM tracked_watchlist WHERE product_id = ? AND priority >= ? AND expires_at > ? LIMIT 1",
                (pid, int(min_priority), now_iso),
            ).fetchone()
        return row is not None

    def list_due_tracked_items(
        self,
        limit: int = 6,
        min_recheck_hours: int = 3,
        now: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """재조회 기한이 지난 항목을 오래 기다린 순으로 돌리며 우선순위당 3시간을 가산한다."""
        if int(limit) <= 0:
            return []
        dt = _now_kst(now)
        now_iso = dt.isoformat()
        stale_iso = (dt - timedelta(hours=max(1, int(min_recheck_hours or 3)))).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM tracked_watchlist
                WHERE expires_at > ?
                  AND (last_checked_at = '' OR last_checked_at <= ?)
                ORDER BY datetime(COALESCE(NULLIF(last_checked_at, ''), created_at),
                                  '-' || (priority * 3) || ' hours'),
                         priority DESC, option_key
                LIMIT ?
                """,
                (now_iso, stale_iso, int(limit)),
            ).fetchall()
        return [dict(r) for r in rows]

    def touch_tracked_item(
        self,
        option_key: str,
        last_price: int = 0,
        now: Optional[datetime] = None,
    ) -> None:
        if not option_key:
            return
        dt = _now_kst(now)
        now_iso = dt.isoformat()
        with self._connect() as conn:
            if int(last_price or 0) > 0:
                conn.execute(
                    "UPDATE tracked_watchlist SET last_checked_at = ?, last_price = ? WHERE option_key = ?",
                    (now_iso, int(last_price), option_key),
                )
            else:
                conn.execute(
                    "UPDATE tracked_watchlist SET last_checked_at = ? WHERE option_key = ?",
                    (now_iso, option_key),
                )

    def promote_tracked_priority(
        self,
        *,
        option_key: str = "",
        product_id: str = "",
        priority: int = 10,
        ttl_days: int = 30,
        now: Optional[datetime] = None,
    ) -> int:
        """유저 알림(opt:/pid:) 대상 항목이 추적 목록에 있으면 우선순위와 만료 기한을 즉시 상향한다."""
        dt = _now_kst(now)
        exp_iso = (dt + timedelta(days=max(1, int(ttl_days or 30)))).isoformat()
        prio = int(priority or 10)
        ok_key = str(option_key or "").strip()
        pid = str(product_id or "").strip()
        with self._connect() as conn:
            if ok_key:
                cur = conn.execute(
                    """
                    UPDATE tracked_watchlist
                    SET priority = MAX(priority, ?),
                        expires_at = CASE WHEN expires_at > ? THEN expires_at ELSE ? END
                    WHERE option_key = ?
                    """,
                    (prio, exp_iso, exp_iso, ok_key),
                )
                return max(0, int(cur.rowcount or 0))
            if pid:
                cur = conn.execute(
                    """
                    UPDATE tracked_watchlist
                    SET priority = MAX(priority, ?),
                        expires_at = CASE WHEN expires_at > ? THEN expires_at ELSE ? END
                    WHERE product_id = ?
                    """,
                    (prio, exp_iso, exp_iso, pid),
                )
                return max(0, int(cur.rowcount or 0))
        return 0

    def record_published(
        self,
        option_key: str,
        product_id: str,
        total_price: int,
        sale_price: int,
        track: str = "A",
        now: Optional[datetime] = None,
    ) -> None:
        if not option_key or total_price <= 0:
            return
        dt = _now_kst(now)
        with self._connect() as conn:
            values = (option_key, str(product_id or ""), int(total_price), int(sale_price), track, dt.isoformat())
            conn.execute(
                """INSERT OR IGNORE INTO publication_history
                   (option_key, product_id, total_price, sale_price, track, published_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                values,
            )
            conn.execute(
                """
                INSERT INTO published_prices (option_key, product_id, total_price, sale_price, track, published_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(option_key) DO UPDATE SET
                    product_id = excluded.product_id,
                    total_price = excluded.total_price,
                    sale_price = excluded.sale_price,
                    track = excluded.track,
                    published_at = excluded.published_at
                """,
                values,
            )

    def get_last_published(self, option_key: str) -> Optional[Dict[str, Any]]:
        if not option_key:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM published_prices WHERE option_key = ?",
                (option_key,),
            ).fetchone()
        return dict(row) if row else None

    def should_reenter_price_drop(
        self,
        option_key: str,
        current_total_price: int,
        drop_pct: float = 5.0,
        window_days: int = 3,
        now: Optional[datetime] = None,
    ) -> Tuple[bool, float]:
        if not option_key or current_total_price <= 0:
            return False, 0.0
        row = self.get_last_published(option_key)
        if not row:
            return False, 0.0
        prev_total = int(row.get("total_price", 0) or 0)
        if prev_total <= 0 or current_total_price >= prev_total:
            return False, 0.0
        try:
            pub_dt = datetime.fromisoformat(row["published_at"])
            if pub_dt.tzinfo is None:
                pub_dt = pub_dt.replace(tzinfo=KST)
        except Exception:
            return False, 0.0

        dt = _now_kst(now)
        if (dt - pub_dt).total_seconds() > window_days * 86400:
            return False, 0.0

        actual_drop = (prev_total - current_total_price) * 100.0 / prev_total
        if actual_drop >= drop_pct:
            return True, round(actual_drop, 1)
        return False, round(actual_drop, 1)

    def get_pending_wait(self, wait_key: str) -> Optional[Dict[str, Any]]:
        if not wait_key:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM pending_wait_deals WHERE wait_key = ?",
                (wait_key,),
            ).fetchone()
        return dict(row) if row else None

    def upsert_pending_wait(
        self,
        wait_key: str,
        source: str,
        post_id: str,
        option_key: str,
        url: str,
        title: str,
        category: str,
        reason: str,
        max_wait_minutes: int = 120,
        now: Optional[datetime] = None,
        product_id: str = "",
        votes: int = 0,
        comments: int = 0,
    ) -> Dict[str, Any]:
        dt = _now_kst(now)
        expires_dt = dt + timedelta(minutes=max_wait_minutes)
        pid_s = str(product_id or "").strip()
        v_int = int(votes or 0)
        c_int = int(comments or 0)
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM pending_wait_deals WHERE wait_key = ?",
                (wait_key,),
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE pending_wait_deals
                    SET option_key = ?, title = ?, category = ?, reason = ?,
                        product_id = CASE WHEN ? != '' THEN ? ELSE product_id END,
                        last_votes = ?, last_comments = ?,
                        last_checked_at = ?, recheck_count = recheck_count + 1
                    WHERE wait_key = ?
                    """,
                    (option_key, title, category, reason, pid_s, pid_s, v_int, c_int, dt.isoformat(), wait_key),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO pending_wait_deals (
                        wait_key, source, post_id, option_key, url, title,
                        category, reason, first_seen_at, last_checked_at, expires_at, recheck_count,
                        product_id, first_votes, first_comments, last_votes, last_comments
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
                    """,
                    (
                        wait_key, source, str(post_id), option_key, url, title,
                        category, reason, dt.isoformat(), dt.isoformat(), expires_dt.isoformat(),
                        pid_s, v_int, c_int, v_int, c_int,
                    ),
                )
            row = conn.execute(
                "SELECT * FROM pending_wait_deals WHERE wait_key = ?",
                (wait_key,),
            ).fetchone()
        return dict(row) if row else {}

    def record_and_summarize_community_sighting(
        self,
        product_id: str,
        source: str,
        post_id: str,
        *,
        option_key: str = "",
        sale_price: int = 0,
        votes: int = 0,
        comments: int = 0,
        downvotes: int = 0,
        window_hours: int = 6,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """동일 상품이 최근 N시간 내 여러 커뮤니티에 동시 등장한 교차 검증 신호를 기록·요약한다."""
        pid = str(product_id or "").strip()
        src = str(source or "").strip().lower()
        empty = {
            "cross_source_count": 1 if src else 0,
            "cross_sources": [src] if src else [],
            "combined_votes": int(votes or 0),
            "combined_comments": int(comments or 0),
            "combined_downvotes": int(downvotes or 0),
            "earliest_seen_at": "",
        }
        if not pid or not pid.isdigit() or not src:
            return empty
        dt = _now_kst(now)
        dt_iso = dt.isoformat()
        cutoff_iso = (dt - timedelta(hours=max(1, int(window_hours or 6)))).isoformat()
        price_i = int(sale_price or 0)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO community_sightings (
                    product_id, source, post_id, option_key, sale_price,
                    votes, comments, downvotes, first_seen_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(product_id, source) DO UPDATE SET
                    post_id = excluded.post_id,
                    option_key = CASE WHEN excluded.option_key != '' THEN excluded.option_key ELSE community_sightings.option_key END,
                    sale_price = CASE WHEN excluded.sale_price > 0 THEN excluded.sale_price ELSE community_sightings.sale_price END,
                    votes = MAX(community_sightings.votes, excluded.votes),
                    comments = MAX(community_sightings.comments, excluded.comments),
                    downvotes = MAX(community_sightings.downvotes, excluded.downvotes),
                    first_seen_at = CASE WHEN community_sightings.updated_at < ? THEN excluded.first_seen_at ELSE community_sightings.first_seen_at END,
                    updated_at = excluded.updated_at
                """,
                (pid, src, str(post_id or ""), str(option_key or ""), price_i, int(votes or 0), int(comments or 0), int(downvotes or 0), dt_iso, dt_iso, cutoff_iso),
            )
            rows = conn.execute(
                """
                SELECT source, sale_price, votes, comments, downvotes, first_seen_at
                FROM community_sightings
                WHERE product_id = ? AND updated_at >= ?
                ORDER BY first_seen_at ASC
                """,
                (pid, cutoff_iso),
            ).fetchall()

        matched = []
        for r in rows:
            rp = int(r["sale_price"] or 0)
            if price_i > 0 and rp > 0:
                lo, hi = min(price_i, rp), max(price_i, rp)
                if hi * 100 > lo * 115:
                    continue
            matched.append(r)
        if not matched:
            return empty
        sources_list = [str(r["source"]) for r in matched]
        earliest = str(matched[0]["first_seen_at"] or "")
        return {
            "cross_source_count": len(sources_list),
            "cross_sources": sources_list,
            "combined_votes": sum(int(r["votes"] or 0) for r in matched),
            "combined_comments": sum(int(r["comments"] or 0) for r in matched),
            "combined_downvotes": sum(int(r["downvotes"] or 0) for r in matched),
            "earliest_seen_at": earliest,
        }

    def should_skip_wait_recheck(
        self,
        wait_key: str,
        recheck_min_minutes: int = 8,
        now: Optional[datetime] = None,
    ) -> Tuple[bool, str]:
        row = self.get_pending_wait(wait_key)
        if not row:
            return False, ""
        dt = _now_kst(now)
        try:
            exp_dt = datetime.fromisoformat(row["expires_at"])
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=KST)
            if dt >= exp_dt:
                return True, "expired"
        except Exception:
            pass
        try:
            last_dt = datetime.fromisoformat(row["last_checked_at"])
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=KST)
            elapsed = (dt - last_dt).total_seconds()
            if elapsed < recheck_min_minutes * 60:
                return True, "cooldown"
        except Exception:
            pass
        return False, ""

    def delete_pending_wait(self, wait_key: str) -> None:
        if not wait_key:
            return
        with self._connect() as conn:
            conn.execute("DELETE FROM pending_wait_deals WHERE wait_key = ?", (wait_key,))

    def pop_expired_waits(self, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        dt = _now_kst(now)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM pending_wait_deals WHERE expires_at <= ?",
                (dt.isoformat(),),
            ).fetchall()
            if rows:
                conn.execute(
                    "DELETE FROM pending_wait_deals WHERE expires_at <= ?",
                    (dt.isoformat(),),
                )
            return [dict(r) for r in rows]

    def cleanup_expired_waits(self, now: Optional[datetime] = None) -> int:
        return len(self.pop_expired_waits(now=now))

    def set_source_cooldown(
        self,
        source: str,
        status_code: int,
        cooldown_minutes: int,
        reason: str = "",
        now: Optional[datetime] = None,
    ) -> None:
        if not source:
            return
        dt = _now_kst(now)
        until = dt + timedelta(minutes=cooldown_minutes)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO source_cooldowns (source, status_code, cooldown_until, reason, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source) DO UPDATE SET
                    status_code = excluded.status_code,
                    cooldown_until = excluded.cooldown_until,
                    reason = excluded.reason,
                    updated_at = excluded.updated_at
                """,
                (source, int(status_code), until.isoformat(), reason or "", dt.isoformat()),
            )

    def get_source_cooldown(
        self,
        source: str,
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        if not source:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM source_cooldowns WHERE source = ?",
                (source,),
            ).fetchone()
        if not row:
            return None
        dt = _now_kst(now)
        try:
            until_dt = datetime.fromisoformat(row["cooldown_until"])
            if until_dt.tzinfo is None:
                until_dt = until_dt.replace(tzinfo=KST)
            if dt < until_dt:
                return dict(row)
        except Exception:
            pass
        return None

    def clear_source_cooldown(self, source: str) -> None:
        if not source:
            return
        with self._connect() as conn:
            conn.execute("DELETE FROM source_cooldowns WHERE source = ?", (source,))

    def get_source_next_allowed(
        self,
        source: str,
        now: Optional[datetime] = None,
    ) -> Optional[datetime]:
        if not source:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT next_allowed_at FROM source_poll_state WHERE source = ?",
                (source,),
            ).fetchone()
        if not row or not row["next_allowed_at"]:
            return None
        dt = _now_kst(now)
        try:
            next_dt = datetime.fromisoformat(str(row["next_allowed_at"]))
            if next_dt.tzinfo is None:
                next_dt = next_dt.replace(tzinfo=KST)
            next_dt = next_dt.astimezone(KST)
            if dt < next_dt:
                return next_dt
        except Exception:
            pass
        return None

    def record_source_poll_result(
        self,
        source: str,
        *,
        ok: bool,
        next_interval_seconds: int = 0,
        blocked: bool = False,
        status_code: int = 200,
        empty: Optional[bool] = None,
        stale: Optional[bool] = None,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        if not source:
            return {}
        dt = _now_kst(now)
        dt_iso = dt.isoformat()
        with self._connect() as conn:
            prev = conn.execute(
                "SELECT * FROM source_poll_state WHERE source = ?",
                (source,),
            ).fetchone()
            ok_runs = int(prev["ok_runs"] or 0) if prev else 0
            fail_runs = int(prev["fail_runs"] or 0) if prev else 0
            block_events = int(prev["block_events"] or 0) if prev else 0
            empty_streak = int(prev["empty_streak"] or 0) if prev and "empty_streak" in prev.keys() else 0
            stale_streak = int(prev["stale_streak"] or 0) if prev and "stale_streak" in prev.keys() else 0
            prev_blocked_since = str(prev["blocked_since"] or "") if prev else ""
            prev_next_allowed = str(prev["next_allowed_at"] or "") if prev else ""

            blocked_minutes = 0
            recovered_minutes = 0
            if ok:
                ok_runs += 1
                if empty is True:
                    empty_streak += 1
                elif empty is False:
                    empty_streak = 0
                if stale is True:
                    stale_streak += 1
                elif stale is False:
                    stale_streak = 0
                if prev_blocked_since:
                    try:
                        prev_dt = datetime.fromisoformat(prev_blocked_since)
                        if prev_dt.tzinfo is None:
                            prev_dt = prev_dt.replace(tzinfo=KST)
                        recovered_minutes = max(1, int((dt - prev_dt.astimezone(KST)).total_seconds() // 60))
                    except Exception:
                        recovered_minutes = 0
                blocked_since = ""
            else:
                fail_runs += 1
                if empty is True:
                    empty_streak += 1
                elif empty is False:
                    empty_streak = 0
                if stale is True:
                    stale_streak += 1
                elif stale is False:
                    stale_streak = 0
                if blocked:
                    block_events += 1
                    blocked_since = prev_blocked_since or dt_iso
                    try:
                        since_dt = datetime.fromisoformat(blocked_since)
                        if since_dt.tzinfo is None:
                            since_dt = since_dt.replace(tzinfo=KST)
                        blocked_minutes = max(0, int((dt - since_dt.astimezone(KST)).total_seconds() // 60))
                    except Exception:
                        blocked_minutes = 0
                else:
                    blocked_since = prev_blocked_since

            if next_interval_seconds > 0:
                next_allowed_at = (dt + timedelta(seconds=int(next_interval_seconds))).isoformat()
            elif blocked and prev_next_allowed:
                next_allowed_at = prev_next_allowed
            else:
                next_allowed_at = ""

            conn.execute(
                """
                INSERT INTO source_poll_state (
                    source, last_polled_at, next_allowed_at, ok_runs, fail_runs,
                    block_events, blocked_since, last_status, empty_streak, stale_streak, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source) DO UPDATE SET
                    last_polled_at = excluded.last_polled_at,
                    next_allowed_at = excluded.next_allowed_at,
                    ok_runs = excluded.ok_runs,
                    fail_runs = excluded.fail_runs,
                    block_events = excluded.block_events,
                    blocked_since = excluded.blocked_since,
                    last_status = excluded.last_status,
                    empty_streak = excluded.empty_streak,
                    stale_streak = excluded.stale_streak,
                    updated_at = excluded.updated_at
                """,
                (
                    source,
                    dt_iso,
                    next_allowed_at,
                    ok_runs,
                    fail_runs,
                    block_events,
                    blocked_since,
                    int(status_code or 0),
                    empty_streak,
                    stale_streak,
                    dt_iso,
                ),
            )
        return {
            "source": source,
            "ok_runs": ok_runs,
            "fail_runs": fail_runs,
            "block_events": block_events,
            "blocked_since": blocked_since,
            "blocked_minutes": blocked_minutes,
            "recovered_minutes": recovered_minutes,
            "empty_streak": empty_streak,
            "stale_streak": stale_streak,
            "next_allowed_at": next_allowed_at,
        }

    def get_source_poll_state(
        self,
        source: str,
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        if not source:
            return None
        dt = _now_kst(now)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM source_poll_state WHERE source = ?",
                (source,),
            ).fetchone()
        if not row:
            return None
        item = dict(row)
        b_since = str(item.get("blocked_since") or "")
        b_mins = 0
        if b_since:
            try:
                s_dt = datetime.fromisoformat(b_since)
                if s_dt.tzinfo is None:
                    s_dt = s_dt.replace(tzinfo=KST)
                b_mins = max(0, int((dt - s_dt.astimezone(KST)).total_seconds() // 60))
            except Exception:
                b_mins = 0
        item["blocked_minutes"] = b_mins
        return item

    def comparison_baseline_summary(
        self,
        *,
        days: int = 30,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """price_observations, peer_prices, comparison_prices의 >=3일 / >=5일 옵션 수를 요약한다."""
        dt = _now_kst(now)
        win_days = max(1, int(days or 30))
        since_date = (dt - timedelta(days=win_days)).strftime("%Y-%m-%d")
        today_str = dt.strftime("%Y-%m-%d")
        summary: Dict[str, Any] = {"window_days": win_days}
        with self._connect() as conn:
            for table in ("price_observations", "peer_prices", "comparison_prices"):
                total_rows = int(
                    conn.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE obs_date BETWEEN ? AND ? AND total_price >= 1000",
                        (since_date, today_str),
                    ).fetchone()[0]
                    or 0
                )
                row = conn.execute(
                    f"""
                    SELECT
                        SUM(CASE WHEN d_cnt >= 3 THEN 1 ELSE 0 END) AS ge_3d,
                        SUM(CASE WHEN d_cnt >= 5 THEN 1 ELSE 0 END) AS ge_5d
                    FROM (
                        SELECT option_key, COUNT(DISTINCT obs_date) AS d_cnt
                        FROM {table}
                        WHERE obs_date BETWEEN ? AND ?
                          AND total_price >= 1000
                          AND shipping_type IN ('free', 'wow_free', 'paid')
                        GROUP BY option_key
                    )
                    """,
                    (since_date, today_str),
                ).fetchone()
                summary[table] = {
                    "total_rows": total_rows,
                    "ge_3d": int((row["ge_3d"] if row else 0) or 0),
                    "ge_5d": int((row["ge_5d"] if row else 0) or 0),
                }
        return summary

    def list_source_poll_states(
        self,
        now: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        dt = _now_kst(now)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM source_poll_state ORDER BY source ASC"
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            b_since = str(item.get("blocked_since") or "")
            b_mins = 0
            if b_since:
                try:
                    s_dt = datetime.fromisoformat(b_since)
                    if s_dt.tzinfo is None:
                        s_dt = s_dt.replace(tzinfo=KST)
                    b_mins = max(0, int((dt - s_dt.astimezone(KST)).total_seconds() // 60))
                except Exception:
                    b_mins = 0
            item["blocked_minutes"] = b_mins
            out.append(item)
        return out

    def prune_old_records(self, days: int = 120, now: Optional[datetime] = None) -> Dict[str, int]:
        """만료된 임시 데이터만 정리한다. 기존 호출의 days 인수는 가격 보존에 영향을 주지 않는다."""
        dt = _now_kst(now)
        with self._connect() as conn:
            c3 = conn.execute("DELETE FROM source_cooldowns WHERE cooldown_until <= ?", (dt.isoformat(),)).rowcount
            c4 = conn.execute("DELETE FROM tracked_watchlist WHERE expires_at <= ?", (dt.isoformat(),)).rowcount
            rank_cutoff = (dt - timedelta(days=14)).isoformat()
            c5 = conn.execute("DELETE FROM category_rank_history WHERE observed_at < ?", (rank_cutoff,)).rowcount
            sighting_cutoff = (dt - timedelta(days=3)).isoformat()
            c6 = conn.execute("DELETE FROM community_sightings WHERE updated_at < ?", (sighting_cutoff,)).rowcount
        return {
            "observations": 0,
            "published": 0,
            "cooldowns": max(0, int(c3 or 0)),
            "watchlist": max(0, int(c4 or 0)),
            "rank_history": max(0, int(c5 or 0)),
            "community_sightings": max(0, int(c6 or 0)),
        }

    def export_sync_payload(
        self,
        days: int = 21,
        max_baselines: int = 120,
        max_per_bucket: int = 30,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """다른 러너(GHA↔한국PC)와 공유할 최근 chart_seed 기준선 및 동종 생필품 단가 표본 추출."""
        dt = _now_kst(now)
        since_date = (dt - timedelta(days=max(7, int(days or 21)))).strftime("%Y-%m-%d")
        baselines: Dict[str, Dict[str, Any]] = {}
        unit_samples: Dict[str, Dict[str, Any]] = {}
        with self._connect() as conn:
            b_rows = conn.execute(
                """
                SELECT option_key, shipping_type,
                       MAX(total_price) AS avg_p,
                       MIN(total_price) AS min_p,
                       MAX(created_at) AS ts,
                       MAX(product_id) AS pid,
                       MAX(category) AS cat,
                       MAX(unit_bucket) AS ub,
                       MAX(metric_type) AS mt
                FROM price_observations
                WHERE source = 'chart_seed' AND obs_date >= ? AND total_price >= 1000
                GROUP BY option_key, shipping_type
                ORDER BY ts DESC
                LIMIT ?
                """,
                (since_date, max(1, int(max_baselines or 120))),
            ).fetchall()
            for r in b_rows:
                ok_key = str(r["option_key"] or "").strip()
                st = str(r["shipping_type"] or "").strip().lower()
                avg_p = int(r["avg_p"] or 0)
                min_p = int(r["min_p"] or 0)
                if not is_comparable_option_key(ok_key) or st not in ("free", "wow_free", "paid") or avg_p < 1000:
                    continue
                if ok_key not in baselines:
                    baselines[ok_key] = {
                        "pid": str(r["pid"] or ""),
                        "st": st,
                        "cat": str(r["cat"] or "general"),
                        "avg": avg_p,
                        "min": min_p if min_p >= 1000 else avg_p,
                        "ub": str(r["ub"] or ""),
                        "mt": str(r["mt"] or ""),
                        "mv": None,
                        "ts": str(r["ts"] or ""),
                    }

            u_rows = conn.execute(
                """
                SELECT option_key, product_id, obs_date, shipping_type,
                       total_price, category, metric_type, metric_value, unit_bucket, created_at
                FROM price_observations
                WHERE unit_bucket != ''
                  AND metric_value IS NOT NULL
                  AND metric_value > 0
                  AND source != 'd1_sync'
                  AND shipping_type IN ('free', 'wow_free')
                  AND option_key NOT LIKE 'toss:%'
                  AND obs_date >= ?
                ORDER BY obs_date DESC, created_at DESC
                """,
                (since_date,),
            ).fetchall()
            bucket_counts: Dict[str, int] = {}
            seen_bucket_opts: set = set()
            cap_per_bucket = max(1, int(max_per_bucket or 30))
            for r in u_rows:
                ub = str(r["unit_bucket"] or "").strip()
                ok_key = str(r["option_key"] or "").strip()
                mt = str(r["metric_type"] or "").strip()
                mv = r["metric_value"]
                p = int(r["total_price"] or 0)
                if (
                    not ub
                    or not mt
                    or mv is None
                    or float(mv) <= 0
                    or p < 1000
                    or not is_comparable_option_key(ok_key)
                    or not is_valid_unit_bucket_value(ub, mt, float(mv))
                ):
                    continue
                pair = (ub, ok_key)
                if pair in seen_bucket_opts or bucket_counts.get(ub, 0) >= cap_per_bucket:
                    continue
                seen_bucket_opts.add(pair)
                bucket_counts[ub] = bucket_counts.get(ub, 0) + 1
                unit_samples[f"{ub}|{ok_key}"] = {
                    "ok": ok_key,
                    "pid": str(r["product_id"] or ""),
                    "d": str(r["obs_date"] or ""),
                    "st": str(r["shipping_type"] or ""),
                    "p": p,
                    "cat": str(r["category"] or "general"),
                    "mt": mt,
                    "mv": round(float(mv), 4),
                    "ub": ub,
                    "ts": str(r["created_at"] or ""),
                }
        return {"baselines": baselines, "unit_samples": unit_samples}

    def import_sync_payload(
        self,
        payload: Optional[Dict[str, Any]],
        now: Optional[datetime] = None,
    ) -> Dict[str, int]:
        """D1에서 내려받은 3주 기준선과 단가 표본을 로컬 DB에 반영한다."""
        if not isinstance(payload, dict):
            return {"baselines_imported": 0, "unit_samples_imported": 0}
        dt = _now_kst(now)
        b_cnt = 0
        u_cnt = 0

        raw_bases = payload.get("baselines")
        if isinstance(raw_bases, dict):
            for opt_key, info in raw_bases.items():
                if not isinstance(info, dict) or not is_comparable_option_key(str(opt_key or "")):
                    continue
                st = str(info.get("st") or "").strip().lower()
                avg_p = int(info.get("avg", 0) or 0)
                min_p = int(info.get("min", 0) or 0)
                if st not in ("free", "wow_free", "paid") or avg_p < 1000:
                    continue
                prior = self.get_prior_price_stats(opt_key, st, days=30, now=dt)
                if prior and int(prior.get("distinct_days", 0) or 0) >= 3:
                    continue
                pid = str(info.get("pid") or "").strip()
                cat = str(info.get("cat") or "general").strip() or "general"
                ub = str(info.get("ub") or "").strip()
                mt = str(info.get("mt") or "").strip()
                min_val = min_p if min_p >= 1000 else avg_p
                for d_ago, p_val in ((1, avg_p), (2, avg_p), (3, min_val)):
                    obs_d = (dt - timedelta(days=d_ago)).strftime("%Y-%m-%d")
                    self.record_observation(
                        option_key=opt_key,
                        product_id=pid,
                        total_price=p_val,
                        sale_price=p_val,
                        shipping_fee=0,
                        orig_price=0,
                        shipping_type=st,
                        category=cat,
                        source="chart_seed",
                        metric_type=mt,
                        metric_value=None,
                        unit_bucket=ub,
                        obs_date=obs_d,
                        now=dt,
                    )
                b_cnt += 1

        raw_samples = payload.get("unit_samples")
        if isinstance(raw_samples, dict):
            for s in raw_samples.values():
                if not isinstance(s, dict):
                    continue
                ok_key = str(s.get("ok") or "").strip()
                st = str(s.get("st") or "").strip().lower()
                p = int(s.get("p", 0) or 0)
                ub = str(s.get("ub") or "").strip()
                mt = str(s.get("mt") or "").strip()
                d_str = str(s.get("d") or "").strip()
                try:
                    mv = float(s.get("mv") or 0.0)
                except (TypeError, ValueError):
                    mv = 0.0
                if (
                    not is_comparable_option_key(ok_key)
                    or st not in ("free", "wow_free")
                    or p < 1000
                    or not ub
                    or not mt
                    or mv <= 0
                    or not is_valid_unit_bucket_value(ub, mt, mv)
                    or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d_str)
                ):
                    continue
                self.record_observation(
                    option_key=ok_key,
                    product_id=str(s.get("pid") or "").strip(),
                    total_price=p,
                    sale_price=p,
                    shipping_fee=0,
                    orig_price=0,
                    shipping_type=st,
                    category=str(s.get("cat") or "general").strip() or "general",
                    source="d1_sync",
                    metric_type=mt,
                    metric_value=mv,
                    unit_bucket=ub,
                    obs_date=d_str,
                    now=dt,
                )
                u_cnt += 1

        return {"baselines_imported": b_cnt, "unit_samples_imported": u_cnt}

    def audit_integrity(self) -> Dict[str, Any]:
        """가격·단위가격·시드·교차실행기 무결성 점검 결과를 읽기 전용으로 요약한다."""
        with self._connect() as conn:
            total_rows = int(conn.execute("SELECT COUNT(*) FROM price_observations").fetchone()[0] or 0)
            price_corr = int(conn.execute("SELECT COUNT(*) FROM price_corrections").fetchone()[0] or 0)
            metric_corr = int(conn.execute("SELECT COUNT(*) FROM metric_corrections").fetchone()[0] or 0)
            obs = conn.execute(
                """
                SELECT option_key, shipping_type, obs_date, total_price, source,
                       metric_type, metric_value, unit_bucket
                FROM price_observations
                """
            ).fetchall()
            peer_conflicts = conn.execute(
                """
                SELECT p.option_key, p.shipping_type, p.obs_date, p.total_price, r.total_price
                FROM price_observations p
                JOIN peer_prices r
                  ON r.option_key=p.option_key AND r.shipping_type=p.shipping_type AND r.obs_date=p.obs_date
                WHERE p.source NOT IN ('chart_seed', 'd1_sync')
                  AND (p.total_price >= r.total_price * 3 OR r.total_price >= p.total_price * 3)
                """
            ).fetchall()

        oob_bucket: List[str] = []
        absurd_metrics: List[str] = []
        iq_groups: Dict[Tuple[str, str], List[float]] = {}
        series_measured: Dict[Tuple[str, str], Dict[str, int]] = {}
        series_seed: Dict[Tuple[str, str], List[Tuple[str, int]]] = {}
        for r in obs:
            ok, st, dt_s, tp, src, mt, mv, ub = (
                str(r[0]), str(r[1]), str(r[2]), int(r[3] or 0), str(r[4] or ""),
                str(r[5] or ""), r[6], str(r[7] or ""),
            )
            if mv is not None and float(mv) > 0:
                mv_f = float(mv)
                if not is_sane_unit_metric(mt, mv_f, tp):
                    absurd_metrics.append(f"{ok}|{mt}|{mv_f}")
                if ub and not is_valid_unit_bucket_value(ub, mt, mv_f):
                    oob_bucket.append(f"{ok}|{ub}|{mt}|{mv_f}")
                if tp > 0:
                    iq_groups.setdefault((ok, mt), []).append(tp / mv_f)
            if src in ("chart_seed", "d1_sync"):
                series_seed.setdefault((ok, st), []).append((dt_s, tp))
            else:
                prev = series_measured.setdefault((ok, st), {}).get(dt_s)
                if prev is None or tp < prev:
                    series_measured[(ok, st)][dt_s] = tp

        iq_conflicts = [
            f"{k[0]}|{k[1]}"
            for k, vals in iq_groups.items()
            if len(vals) >= 2 and min(vals) > 0 and max(vals) / min(vals) >= 1.5
        ]
        iso_outliers: List[str] = []
        for (ok, st), day_map in series_measured.items():
            if len(day_map) < 5:
                continue
            items = sorted(day_map.items())
            for i, (d_i, p_i) in enumerate(items):
                others = [p_j for j, (_, p_j) in enumerate(items) if j != i]
                med = statistics.median(others)
                if med > 0 and (p_i >= med * 3.0 or p_i * 3.0 <= med):
                    if not any(min(p_i, p_j) * 1.5 >= max(p_i, p_j) for p_j in others if p_j > 0):
                        iso_outliers.append(f"{ok}|{st}|{d_i}|{p_i}")
        seed_conflicts: List[str] = []
        for key, seeds in series_seed.items():
            m_map = series_measured.get(key)
            if not m_map or len(m_map) < 3:
                continue
            med = statistics.median(m_map.values())
            for d_s, p_s in seeds:
                if med > 0 and (p_s >= med * 2.0 or p_s * 2.0 <= med):
                    seed_conflicts.append(f"{key[0]}|{key[1]}|{d_s}|{p_s}")

        return {
            "total_rows": total_rows,
            "oob_unit_bucket": len(oob_bucket),
            "absurd_metrics": len(absurd_metrics),
            "implied_qty_conflicts": len(iq_conflicts),
            "isolated_3x_price_outliers": len(iso_outliers),
            "chart_seed_2x_conflicts": len(seed_conflicts),
            "peer_3x_conflicts": len(peer_conflicts),
            "price_corrections": price_corr,
            "metric_corrections": metric_corr,
            "samples": {
                "oob_unit_bucket": oob_bucket[:5],
                "absurd_metrics": absurd_metrics[:5],
                "implied_qty_conflicts": iq_conflicts[:5],
                "isolated_3x_price_outliers": iso_outliers[:5],
                "chart_seed_2x_conflicts": seed_conflicts[:5],
                "peer_3x_conflicts": [f"{r[0]}|{r[1]}|{r[2]}|{r[3]}:{r[4]}" for r in peer_conflicts[:5]],
            },
        }

    def is_keyword_dm_duplicate(
        self,
        chat_id: str,
        dedup_key: str,
        unit_price: float,
        discount_rate: int = 0,
        *,
        now_ts: Optional[float] = None,
        window_hours: int = 72,
    ) -> bool:
        """동일 구독자·동일 상품 단가 기준 72시간 내 재알림 여부를 판별한다."""
        if not chat_id or not dedup_key:
            return False
        ts = float(now_ts if now_ts is not None else datetime.now(KST).timestamp())
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT unit_price, discount_rate, sent_at
                FROM keyword_dm_history
                WHERE chat_id = ? AND dedup_key = ?
                """,
                (str(chat_id), str(dedup_key)),
            ).fetchone()
        if not row:
            return False
        prev_unit = float(row["unit_price"] or 0.0)
        prev_disc = int(row["discount_rate"] or 0)
        sent_at = int(row["sent_at"] or 0)
        if not (0 <= ts - sent_at < window_hours * 3600):
            return False
        if unit_price > 0 and prev_unit > 0 and unit_price * 100 <= prev_unit * 97:
            return False
        if int(discount_rate or 0) >= 50 and prev_disc < 50:
            return False
        return True

    def record_keyword_dm_sent(
        self,
        chat_id: str,
        dedup_key: str,
        unit_price: float,
        discount_rate: int = 0,
        *,
        now_ts: Optional[float] = None,
    ) -> None:
        """구독자 키워드 DM 발송 이력을 기록하고 14일 이전 항목을 정리한다."""
        if not chat_id or not dedup_key:
            return
        ts = int(now_ts if now_ts is not None else datetime.now(KST).timestamp())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO keyword_dm_history (chat_id, dedup_key, unit_price, discount_rate, sent_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(chat_id, dedup_key) DO UPDATE SET
                    unit_price = excluded.unit_price,
                    discount_rate = excluded.discount_rate,
                    sent_at = excluded.sent_at
                """,
                (str(chat_id), str(dedup_key), float(unit_price), int(discount_rate or 0), ts),
            )
            conn.execute("DELETE FROM keyword_dm_history WHERE sent_at < ?", (ts - 14 * 86400,))
