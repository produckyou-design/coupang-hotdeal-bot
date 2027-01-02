// 키는 저장된 구독과 버튼에 쓰인다. 세부 품목은 상품명으로만 판별한다.
export const topics = {
  it: [
    ["acc","주변기기·충전",/마우스|키보드|충전기|보조\s*배터리|충전\s*케이블|usb\s*허브|무선\s*충전|폰\s*케이스|보호\s*필름/i],
    ["kitchen","주방가전",/에어프라이어|커피머신|전기밥솥|전자레인지(?!\s*(?:용(?:\s|$)|용기|밥용기|냉동밥|보관|찜기|계란\s*찜기|라면기|조리기|그릇|도시락|덮개|커버|탈취|매트|정리|수납|선반))|식기세척기|냉장고(?!\s*(?:용(?:\s|$)|용기|탈취|정리|수납|바구니|트레이|매트|선반|커버|덮개))|정수기|믹서기|인덕션|토스터/],
    ["home","생활가전",/세탁기|건조기|청소기|제습기|공기청정기|가습기|면도기|선풍기|헤어드라이어|헤어드라이기|드라이기|고데기|매직기|전동\s*칫솔|구강세정기|에어컨/],
    ["pc","컴퓨터·모니터",/노트북|모니터|맥북|데스크탑|데스크톱|그래픽\s*카드|게이밍\s*pc|ssd|메모리\s*카드/i],
    ["mobile","휴대폰·태블릿",/스마트폰|아이폰|아이패드|갤럭시탭|갤럭시s\d|태블릿|자급제/i],
    ["audio","음향·영상",/이어폰|헤드셋|헤드폰|스피커|에어팟|사운드바|텔레비전|프로젝터|스마트\s*tv|oled\s*tv/i],
  ],
  food: [
    ["health","비타민·건강식품",/종합비타민|멀티비타민|비타민[bcde]\d*|오메가3|프로바이오틱스|루테인|영양제/i],
    ["snack","과자·디저트",/과자|초콜릿|젤리|사탕|쿠키|스낵|크래커|감자칩|아이스크림|초코파이|케이크|케익|다이제|닥터유|비쵸비|치토스|콘칲|콘칩|프링글스|홈런볼|빈츠|오예스|몽쉘|카스타드|마가렛트|쿠크다스|빼빼로|꼬깔콘|맛동산|새우깡|팝콘|크런키|로아커|누텔라|칸쵸|롯데웰푸드|마카다미아|초코바|프로틴바|에너지바|비스킷|웨하스|카스테라|베이글|단팥빵|슈크림|티라미수|마카롱|와플|도넛|크림빵|푸딩|산과들에|달밤|맛밤|군밤|약밤|깐밤|알밤/],
    ["meal","라면·간편식",/라면|컵면|볶음면|컵누들|즉석밥|햇반|만두|밀키트|냉동피자|국밥|갈비탕|죽세트|크림\s*파스타|크림\s*스프|크림\s*우동|까르보나라|크림\s*리조또|크림\s*떡볶이/],
    ["coffee","커피·차",/커피|라떼|아메리카노|콜드브루|에스프레소|원두|드립백|녹차|홍차|보리차|허브티|티백|콤부차|생강청|유자청|레몬청|자몽청|모과청|배도라지청|과일청|매실청|매실액|꿀차|율무차|쌍화차|대추차/],
    ["water","생수·음료",/생수|삼다수|백산수|아이시스|탄산수|콜라|사이다|주스|이온음료|파워에이드|소다|애사비|탄산음료|토레타|포카리|게토레이|웰치스|환타|스프라이트|닥터페퍼|칠성|나랑드|몬스터|레드불|아이스티|에이드|식혜|미닛메이드|코코팜|빅토리아/],
    ["dairy","유제품·두유",/우유|두유|콩물|오트밀크|아몬드밀크|요거트|요구르트|치즈|버터|크림치즈|생크림|휘핑크림|연유|분유|앱솔루트|압타밀|산양분유|임페리얼\s*XO|아이엠마더/],
    ["fresh","신선식품",/계란|달걀|유정란|백색란|동물복지란|훈제란|구운란|특란|대란|왕란|사과|감귤|바나나|방울토마토|한우|삼겹살|닭가슴살|고등어|간장게장|양념게장|게장|고구마|양파|감자|파인애플|골드파인|델몬트|오렌지|망고|키위|자두|체리|포도|복숭아|블루베리|샤인머스켓|레몬|수박|멜론|참외|곶감|아보카도/],
    ["pantry","쌀·양념·식재료",/백미|현미|햅쌀|잡곡|국산콩|서리태|검은콩|간장|고추장|된장|식용유|올리브유|카놀라유|참기름|들기름|밀가루|참치캔|육수|다시팩|다시다|카레|짜장/],
  ],
  clothes: [
    ["shoes","신발·가방",/운동화|스니커즈|러닝화|슬리퍼|샌들|크로스백|백팩|토트백/],
    ["outer","아우터",/패딩|재킷|자켓|바람막이|코트|점퍼|후리스|플리스/],
    ["under","속옷·양말",/양말|팬티|속옷|브래지어|드로즈|브라렛/],
    ["sport","운동복·잠옷",/운동복|트레이닝|레깅스|수영복|잠옷|파자마/],
    ["bottom","하의·원피스",/바지|팬츠|슬랙스|스커트|치마|원피스/],
    ["top","상의",/셔츠|후드티|맨투맨|반팔티|긴팔티|가디건|카디건|블라우스|스웨터|니트(?!릴)/],
  ],
  living: [
    ["baby","기저귀·육아위생",/기저귀|아기\s*물티슈|유아\s*물티슈|젖병\s*세정제/],
    ["paper","휴지·물티슈",/휴지|화장지|물티슈|각티슈|키친\s*타월|키친\s*타올|마이비데|비데\s*티슈|크리넥스/],
    ["wash","세탁·청소",/세제|유연제|표백제|청소포|수세미|청소솔|베이킹소다|탈취제|방향제/],
    ["care","욕실·위생",/샴푸|린스|치약|칫솔|바디워시|비누|핸드워시|생리대|가글/],
    ["storage","주방·수납",/프라이팬|후라이팬|냄비|밀폐\s*용기|지퍼백|트롤리|정리함|선반|행거|옷걸이|위생롤백|위생백|물약병|공병|찜기|밥용기|냉동밥용기|보관용기|계란찜기|라면기|조리기|조리도구|저울|도시락통|내열유리|테팔|매직핸즈|궁중팬|에그팬|그릴팬|세트\s*팬|웍|도마|칼세트/],
  ],
  pet: [
    ["food","사료",/사료(?!\s*(?:측정|계량)?\s*저울)|키블|주식캔/],
    ["treat","간식",/간식|덴탈껌|츄르|동결건조|짜먹는/],
    ["care","위생·용품",/모래|배변\s*패드|스크래처|캣타워|목줄|하네스|장난감|샴푸|저울/],
  ],
};

// 새 분야는 첫 화면에서 분야 자체를 구독한다. 패턴은 상품 종류를 가리키는 이름으로 제한한다.
export const broadFields = new Map([
  ["beauty", ["뷰티·화장품", /선크림|선쿠션|선스틱|썬크림|수분\s*크림|클렌징\s*폼|클렌징\s*오일|파운데이션|립스틱|립틴트|마스카라|아이섀도|마스크\s*팩|토너\s*패드|에센스\s*커버\s*팩트|쿠션\s*팩트|바세린|멀티밤|향수|메이크업|화장품|레티놀|화장\s*파우치|메이크업\s*파우치/]],
  ["sports", ["스포츠·운동", /덤벨|아령|케틀벨|요가매트|폼롤러|실내자전거|축구공|농구공|배드민턴라켓|테니스라켓|골프공|수경|줄넘기/]],
  ["camp", ["캠핑·아웃도어", /텐트|캠핑\s*의자|캠핑\s*체어|캠핑\s*테이블|캠핑\s*랜턴|캠핑\s*버너|침낭|타프|코펠|등산\s*스틱|등산\s*배낭|낚싯대|낚시대/]],
  ["car", ["자동차용품", /와이퍼|엔진오일|차량용\s*방향제|차량용\s*거치대|차량용\s*충전기|차량용\s*청소기|블랙박스|카매트|트렁크\s*매트|세차\s*타월|워셔액|타이어\s*공기압/]],
  ["interior", ["가구·인테리어", /매트리스|소파|쇼파|거실장|협탁|식탁|책장|책상|서랍장|암막\s*커튼|침대\s*프레임|차렵\s*이불|카페트|(?<!플)러그|인테리어\s*조명/]],
  ["books", ["도서·문구", /그림책|동화책|그림사전|학습만화|참고서|문제집|수험서|소설책|장편소설|에세이집|볼펜|만년필|형광펜|색연필|스케치북|복사용지|다이어리|포스트잇/]],
  ["hobby", ["완구·취미", /레고|보드게임|직소퍼즐|프라모델|피규어|미니카|블록완구|인형놀이|봉제인형|무선조종자동차|플레이도우/]],
  ["tools", ["공구·DIY", /전동\s*드릴|임팩\s*드라이버|전동\s*드라이버|드릴\s*비트|공구\s*세트|토크\s*렌치|몽키\s*스패너|전동톱|레이저\s*거리\s*측정기|글루건|육각\s*렌치/]],
  ["garden", ["원예·식물", /분갈이\s*흙|배양토|모종삽|전지\s*가위|원예\s*가위|화분\s*받침|자동\s*급수\s*화분|식물\s*영양제|채소\s*모종|다육\s*식물|공기\s*정화\s*식물|꽃\s*씨앗/]],
]);

const PET_HINT_RE = /강아지|고양이|반려\s*[견묘동]|애견|애묘|캣타워|배변\s*패드|고양이\s*모래/;
const NON_IT_MICROWAVE_COOKWARE_RE = /(?:전자레인지|전자렌지)\s*(?:용(?:\s|$)|용기|밥용기|냉동밥\s*용기|보관\s*용기|찜기|계란\s*찜기|라면기|조리기|그릇|도시락(?:통)?|덮개|커버|탈취|매트|정리|수납|선반)/;
const NON_IT_FRIDGE_ACCESSORY_RE = /냉장고\s*(?:용(?:\s|$)|용기|탈취|정리|수납|바구니|트레이|매트|선반|커버|덮개)/;
const EXPLICIT_BEAUTY_RE = /(?:선|썬|수분|핸드|바디|아이|시카|보습|영양|재생|미백|탄력|진정|톤업|비비|cc|bb)\s*크림|선쿠션|선스틱|클렌징|파운데이션|립스틱|립틴트|립밤|마스카라|아이섀도|마스크\s*팩|토너\s*패드|토너|쿠션\s*팩트|바세린|멀티밤|시카밤|시카플라스트|향수|세럼|앰플|로션|미스트|아이브로우|블러셔|컨실러|화장품|스킨케어/i;

export function topicFor(group, title) {
  const name = String(title || "").replace(/\s+/g," ").trim();
  const find = key => topics[key].find(([, ,pattern])=>pattern.test(name));
  // 기존 D1에 'beauty'로 잘못 저장된 생크림·케이크 등 식품은 상품명으로 교정한다.
  if (group === "beauty" && !PET_HINT_RE.test(name) && !broadFields.get("beauty")[1].test(name) && !EXPLICIT_BEAUTY_RE.test(name)) {
    const foodChild = find("food");
    if (foodChild) return ["food", "food." + foodChild[0]];
  }
  if (broadFields.has(group)) return [group,group];
  // 반려동물 힌트가 뚜렷하면 샴푸/영양제 등이 생활/식품으로 빠지지 않게 pet으로 우선 분류한다.
  if (group !== "pet" && PET_HINT_RE.test(name)) {
    const child = find("pet");
    return ["pet", child ? "pet."+child[0] : "pet"];
  }
  // 반려동물 장난감이나 그래픽카드처럼 다른 분야 이름이 일부 겹치는 경우를 피한다.
  if (group !== "pet") {
    const match = [...broadFields].find(([, [,pattern]])=>pattern.test(name));
    if (match) return [match[0],match[0]];
  }
  if (group === "it" && NON_IT_MICROWAVE_COOKWARE_RE.test(name) && !/본체\s*포함|전자레인지\s*본체/.test(name)) {
    return ["living", "living.storage"];
  }
  if (group === "it" && NON_IT_FRIDGE_ACCESSORY_RE.test(name) && !/본체\s*포함|냉장고\s*본체/.test(name)) {
    const child = find("living");
    return ["living", child ? "living." + child[0] : "living"];
  }
  if (Object.hasOwn(topics,group)) {
    const child = find(group);
    return [group,child ? group+"."+child[0] : group];
  }
  // 기존 분류에 없는 상품은 분야가 하나로 좁혀질 때만 보낸다.
  const matches = Object.keys(topics).filter(key=>key!=="pet" && find(key));
  if (matches.length !== 1) return [];
  const key = matches[0];
  return [key,key+"."+find(key)[0]];
}

export const DEFAULT_AI_MODEL = "@cf/aisingapore/gemma-sea-lion-v4-27b-it";

const VALID_CODE_MAP = (() => {
  const map = new Map();
  for (const [parent, children] of Object.entries(topics)) {
    map.set(parent, [parent, parent]);
    for (const [sub] of children) {
      map.set(`${parent}.${sub}`, [parent, `${parent}.${sub}`]);
    }
  }
  for (const field of broadFields.keys()) {
    map.set(field, [field, field]);
  }
  return map;
})();

export const ALL_TOPIC_CODES = [...VALID_CODE_MAP.keys(), "none"];

export function validTopicPair(code) {
  if (typeof code !== "string") return [];
  return VALID_CODE_MAP.get(code.trim()) || [];
}

export function needsAiClassification(pair) {
  if (!Array.isArray(pair) || pair.length < 2 || !pair[0]) return true;
  return pair[0] === pair[1] && Object.hasOwn(topics, pair[0]);
}

export function extractAiContent(res) {
  if (res == null) return null;
  let raw = res.response ?? res.choices?.[0]?.message?.content ?? res;
  if (typeof raw === "object" && raw !== null) return raw;
  if (typeof raw !== "string") return null;
  let text = raw
    .replace(/<(?:think|thought)>[\s\S]*?<\/(?:think|thought)>/gi, "")
    .replace(/^```(?:json)?\s*/i, "")
    .replace(/\s*```$/i, "")
    .trim();
  try {
    return JSON.parse(text);
  } catch {
    const start = text.indexOf("{");
    const end = text.lastIndexOf("}");
    if (start >= 0 && end > start) {
      try {
        return JSON.parse(text.slice(start, end + 1));
      } catch {
        return null;
      }
    }
    return null;
  }
}

export function buildTaxonomyPrompt() {
  const parentNames = {
    it: "가전·IT",
    food: "식료품",
    clothes: "의류",
    living: "생활용품",
    pet: "반려동물",
  };
  const subLines = Object.entries(topics).map(([parent, children]) => {
    const items = children.map(([id, label]) => `${parent}.${id}(${label})`).join(", ");
    return `- ${parent}(${parentNames[parent]} 전체): ${items}`;
  });
  const broadLine = [...broadFields]
    .map(([id, [label]]) => `${id}(${label})`)
    .join(", ");

  return [
    "너는 한국 쿠팡 핫딜 상품명을 아래 분류 코드 중 정확히 하나로 분류하는 분류기다.",
    "",
    "[세부 품목 코드 — 가장 구체적인 코드를 우선 선택]",
    ...subLines,
    "",
    "[단일 분야 코드]",
    `- ${broadLine}`,
    "",
    "[판단 불가/예외]",
    "- 세부 품목이 애매하면 상위 5개 코드(it, food, clothes, living, pet)만 쓸 수 있고, 도저히 알 수 없으면 none",
    "",
    "[핵심 구분 규칙]",
    "1. 강아지·고양이·반려동물용 상품(강아지옷·펫치약·사료·간식·장난감)은 모두 pet.food / pet.treat / pet.care (단, 아기 치발기·유아공 등 영유아 용품은 pet 금지 → living.baby 또는 hobby).",
    "2. 사람용 스킨케어·화장품·선크림·립·클렌징·멀티밤·향수만 beauty.",
    "3. TV·스마트TV·프로젝터·사운드바·스피커·이어폰·헤드폰은 it.audio.",
    "4. 스팸·햄·통조림·레토르트 소스·쌀·양념·오일·김치·김은 food.pantry, 라면·우동·컵라면·즉석밥·국/탕·밀키트·냉동만두/피자/치킨너겟은 food.meal.",
    "5. 생수·탄산음료·제로음료·에이드·주스·아이스티·이온음료는 food.water, 원두·캡슐커피·믹스커피·녹차/홍차/티백/보리차/콤부차는 food.coffee.",
    "6. 멀티비타민·유산균·오메가3·프로틴·단백질쉐이크·홍삼·영양제는 food.health.",
    "7. 과자·스낵·시리얼·초콜릿·젤리·사탕·빵·케이크·아이스크림은 food.snack, 우유·두유·요거트·치즈·버터는 food.dairy, 정육·수산·과일·채소·계란은 food.fresh.",
    "8. 공구·드릴·렌치·가위·글루건 등 하드웨어는 tools, 가구·이불·베개·커튼·매트·조명은 interior.",
    "9. 도서·문제집·노트·펜·풀/문구/사무용품은 books, 장난감·보드게임·퍼즐·피규어·레고는 hobby, 등산·캠핑·낚시는 camp, 헬스·구기·수영·골프·러닝장비는 sports, 자동차·오토바이용품(김서림방지제·워셔액·핸들토시 포함)은 car.",
    "10. 테이프클리너·돌돌이·니트릴장갑·세제·청소포는 living.wash, 핫팩·구강·욕실·면도날·개인위생은 living.care, 일회용기·종이컵·나무젓가락·수납함·분무기·주방조리도구·옷걸이는 living.storage, 신발깔창·신발방수스프레이·신발·가방은 clothes.shoes.",
    "",
    '반드시 JSON만 출력하라: {"results":[{"id":0,"code":"food.water"}]} (입력 id와 1:1 일치, 설명 금지)',
  ].join("\n");
}

const RESPONSE_SCHEMA = {
  type: "json_schema",
  json_schema: {
    type: "object",
    properties: {
      results: {
        type: "array",
        items: {
          type: "object",
          properties: {
            id: { type: "integer" },
            code: { type: "string", enum: ALL_TOPIC_CODES },
          },
          required: ["id", "code"],
          additionalProperties: false,
        },
      },
    },
    required: ["results"],
    additionalProperties: false,
  },
};

function runWithTimeout(promise, timeoutMs) {
  let timer;
  return Promise.race([
    Promise.resolve(promise),
    new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error("ai_timeout")), timeoutMs);
    }),
  ]).finally(() => clearTimeout(timer));
}

export async function classifyTopicsWithAi(ai, entries, opts = {}) {
  const out = new Map();
  if (!ai || typeof ai.run !== "function" || !Array.isArray(entries) || !entries.length) {
    return out;
  }
  const model = opts.model || DEFAULT_AI_MODEL;
  const batchSize = Math.max(1, Number(opts.batchSize || 15));
  const timeoutMs = Math.max(500, Number(opts.timeoutMs || 8000));
  const useSchema = opts.useSchema ?? true;
  const systemPrompt = buildTaxonomyPrompt();

  for (let start = 0; start < entries.length; start += batchSize) {
    const batch = entries.slice(start, start + batchSize);
    const lines = batch.map(entry => {
      const hint = entry.group && entry.group !== "general" ? ` [힌트:${entry.group}]` : "";
      return `${entry.idx}${hint}: ${String(entry.title || "").trim()}`;
    });
    const payload = {
      messages: [
        { role: "system", content: systemPrompt },
        { role: "user", content: "다음 상품들을 분류하라:\n" + lines.join("\n") },
      ],
      temperature: 0,
      max_tokens: opts.maxTokens || 768,
    };
    if (useSchema) {
      payload.response_format = RESPONSE_SCHEMA;
    }
    try {
      const res = await runWithTimeout(ai.run(model, payload), timeoutMs);
      const parsed = extractAiContent(res);
      const rows = Array.isArray(parsed?.results) ? parsed.results : [];
      for (const row of rows) {
        const idx = Number(row?.id);
        const pair = validTopicPair(row?.code);
        if (Number.isInteger(idx) && pair.length === 2) {
          out.set(idx, pair);
        }
      }
    } catch {
      // Fail-open: return any batches resolved so far and keep regex fallback for misses.
    }
  }
  return out;
}

export async function resolveItemTopics(env, items, opts = {}) {
  if (!Array.isArray(items) || !items.length) return [];
  const pairs = items.map(item => topicFor(item?.category, item?.title));
  if (typeof env?.AI?.run !== "function") return pairs;

  const unresolved = [];
  for (let i = 0; i < items.length; i += 1) {
    const title = String(items[i]?.title || "").trim();
    if (!title) continue;
    if (needsAiClassification(pairs[i])) {
      unresolved.push({ idx: i, title, group: String(items[i]?.category || "") });
    }
  }
  if (!unresolved.length) return pairs;

  const aiMap = await classifyTopicsWithAi(env.AI, unresolved, {
    model: env.AI_TOPIC_MODEL || opts.model || DEFAULT_AI_MODEL,
    ...opts,
  });
  for (const [idx, pair] of aiMap.entries()) {
    if (pairs[idx]?.[0] === "pet" && pair[0] !== "pet") {
      pairs[idx] = ["pet", "pet.care"];
    } else {
      pairs[idx] = pair;
    }
  }
  return pairs;
}
