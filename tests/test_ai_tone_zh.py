"""中文 AI 腔检测：只验证行为（命中/不命中、引号豁免、双门槛、白名单、例句可锚定），不复述阈值。

反例与正例大多取自源项目 oh-story-claudecode 的回归用例（test-ai-patterns.sh）。
"""

from __future__ import annotations

import pytest

from novelforge.craft.ai_tone import scan_ai_tone
from novelforge.craft.ai_tone_zh import scan


def _rules(text: str, **kw) -> dict[str, object]:
    return {h.rule: h for h in scan(text, **kw).hits}


def _lines(*lines: str) -> str:
    return "\n".join(lines) + "\n"


# 约 700 字的普通网文：有对话、有一次"仿佛"、有"不是"问句，不该有任何命中。
HUMAN = _lines(
    "陈默推开门的时候，天还没亮透。院子里的积雪被人踩出一条歪歪扭扭的小路，一直通到灶房门口。",
    "",
    "“起这么早？”老周蹲在灶前添柴，头也没回。",
    "",
    "“睡不着。”陈默把外套搭在椅背上，凑过去烤手，“昨晚那趟货，你看见没有？”",
    "",
    "“看见了，三辆车，都没挂牌。”老周往灶膛里又塞了一根劈柴，火苗呼地蹿高，映得他半边脸通红，“你要是想问是谁的，我劝你别问。”",
    "",
    "陈默没接话。他走到窗边，推开一条缝，冷风夹着碎雪灌进来，吹得桌上的账本哗啦啦翻了几页，灯影仿佛也跟着晃了晃。",
    "",
    "“账不对。”他忽然说。",
    "",
    "老周手里的柴停住了。“哪一笔？”",
    "",
    "“月初那笔进货，写的是三百斤，实际只收了两百一。”陈默把账本翻到那一页，指给他看，“差的九十斤去哪了？是不是你记错了？”",
    "",
    "老周沉默了好一阵，才闷闷地开口：“你先把粥喝了，凉了就不好喝。”",
    "",
    "那天上午，陈默没有再提账本的事。他帮着卸了两车煤，又把后院漏雨的棚子重新苫了一遍，直到太阳偏西，才回屋换了身干衣裳。",
)

# 每条都是源项目判为"blocking"的句式，叙述层。
AI_NARRATION = _lines(
    "他不是冷漠，而是绝望。",
    "声音不高，第一句却稳稳压住了整个大厅。",
    "没有伴奏，没有和声，没有提词器。",
    "气息拉满不断，是真嗓子，不是修音修出来的。",
    "他把口琴收进兜里，转身进了后台。",
    "没人知道，这才刚刚开头。",
    "这一切都结束了。这一夜注定无眠。",
)


def _assert_anchored(text: str, report) -> None:
    for hit in report.hits:
        assert 1 <= len(hit.examples) <= 3
        for ex in hit.examples:
            assert ex in text and 0 < len(ex) <= 120, (hit.rule, ex)


class TestBlockingPatterns:
    def test_ai_narration_triggers_every_pattern_rule_with_anchored_examples(self):
        report = scan(AI_NARRATION)
        got = {h.rule for h in report.hits if h.kind == "pattern"}
        assert got >= {
            "zh.negation_flip",
            "zh.voice_contrast",
            "zh.negation_parade",
            "zh.reverse_negation",
            "zh.trailer_ending",
            "zh.trailer_summary",
        }
        _assert_anchored(AI_NARRATION, report)
        # 例句取整句，补丁步骤可以直接拿去锚定
        assert "他不是冷漠，而是绝望。" in _rules(AI_NARRATION)["zh.negation_flip"].examples
        assert report.language == "zh"

    def test_every_rule_has_a_count_even_when_silent(self):
        report = scan(HUMAN)
        assert report.hits == ()
        assert {
            "zh.negation_flip",
            "zh.stock_phrase",
            "zh.simile",
            "zh.repeat_loop",
            "zh.meta_leak",
        } <= set(report.counts)
        assert report.counts["zh.simile"] == 1  # "仿佛"出现一次：计数但不越界

    def test_plain_human_passage_with_dialogue_has_no_hits(self):
        assert scan(HUMAN).hits == ()

    def test_hits_are_ordered_pattern_first_then_density_desc(self):
        text = AI_NARRATION + "他深吸一口气，缓缓抬手，微微点头，轻轻一笑，淡淡地说。\n" * 6
        hits = scan(text).hits
        kinds = [h.kind for h in hits]
        assert kinds == sorted(kinds, key=lambda k: k != "pattern")
        for kind in ("pattern", "density"):
            ks = [h.per_k for h in hits if h.kind == kind]
            assert ks == sorted(ks, reverse=True)
        assert any(h.kind == "density" for h in hits)

    def test_dispatcher_routes_chinese_projects_here(self):
        assert [h.rule for h in scan_ai_tone(AI_NARRATION, "zh-CN").hits] == [
            h.rule for h in scan(AI_NARRATION).hits
        ]


class TestQuoteMasking:
    FLIP = "他不是冷漠，而是绝望。"

    def test_flip_in_dialogue_is_exempt_but_same_sentence_in_narration_is_reported(self):
        assert "zh.negation_flip" not in _rules(f"他低声说：“{self.FLIP}”\n")
        assert "zh.negation_flip" in _rules(f"{self.FLIP}\n")
        assert "zh.negation_flip" in _rules(f"他低声说，{self.FLIP}\n")

    @pytest.mark.parametrize(
        "o,c", [("“", "”"), ("「", "」"), ("『", "』"), ("【", "】"), ('"', '"')]
    )
    def test_every_quote_style_hides_dialogue_but_not_narration(self, o, c):
        line = "声音不大，却带着火气。"
        assert "zh.voice_contrast" not in _rules(f"旁边的人说{o}他{line}{c}\n")
        assert "zh.voice_contrast" in _rules(f"他{line}\n")

    def test_unclosed_quote_does_not_swallow_following_narration(self):
        text = _lines(
            "她终于开口：“我不想再提这件事。",
            "他没接话。",
            "他不是不明白，是懒得解释。",
            "她低头，“算了。”",
        )
        assert "zh.negation_flip" in _rules(text)

    def test_units_count_only_narration(self):
        narration = "他走过长长的巷子。" * 250
        dialogue = "“" + "你好呀你好呀" * 500 + "”\n"
        assert scan(narration + "\n").units == scan(narration + "\n" + dialogue).units > 1.0

    def test_html_comments_and_front_matter_are_not_prose(self):
        text = _lines(
            "---",
            "title: 他不是冷漠，而是绝望",
            "---",
            "<!-- 他不是冷漠，而是绝望 -->",
            "她把伞递给他。<!-- 声音不大，却 -->他没接。",
        )
        assert scan(text).hits == ()

    def test_unclosed_comment_does_not_hide_the_chapter(self):
        assert "zh.negation_flip" in _rules(
            _lines("<!-- 作者备注", "这不是夸奖，而是命令。", "他把门带上。")
        )

    def test_fence_wrapper_around_the_whole_chapter_is_still_scanned(self):
        assert "zh.negation_flip" in _rules(
            _lines("```draft", "他不是冷漠，而是绝望。", "她推门出去。")
        )


class TestNegationFlipBoundaries:
    FLIPS = [
        "他不是冷漠，而是绝望。",
        "她不是害怕，是累了。",
        "他不是笨是太急。",
        "他不是冷漠；是绝望。",
        "它不是普通的粥！\n是药。",
        "中年男人消失了。\n\n不是被拖走。\n\n是整个人像被橡皮擦抹掉，全没了。",
        "他冷笑一声。这不是巧合，是有人安排的。",
    ]
    NATURAL = [
        "是不是这里不该报。",
        "她不是不想走，也不是不敢走。",
        "他不是讨厌你，只是累了。",
        "他不是走了，可是没人发现。",
        "他不是不愿意，于是答应了。",
        "她不是生气，倒是有点担心。",
        "他不是哭就是闹。",
        "这事不是真的就是假的。",
        "这不是你的东西，是吗？",
        "他不是傻子，是吧。",
        "不是这样，是嘛。",
        "他不是第一次来。\n\n是的，他还记得门口那盏灯。",
        "他不是没听见。是啊，他只是没回头。",
    ]

    @pytest.mark.parametrize("text", FLIPS)
    def test_real_flips_are_reported(self, text):
        assert "zh.negation_flip" in _rules(text + "\n")

    @pytest.mark.parametrize("text", NATURAL)
    def test_conjunctions_either_or_and_tag_questions_are_not_flips(self, text):
        assert "zh.negation_flip" not in _rules(text + "\n")

    def test_full_width_indent_between_paragraphs_is_skipped(self):
        assert "zh.negation_flip" in _rules("　　不是被拖走。\n\n　　是整个人消失了。\n")


class TestOtherBlockingPatterns:
    def test_negation_parade_only_on_real_parades(self):
        text = _lines(
            "没有伴奏，没有和声，没有提词器。",
            "他没炫技，没有那种一张嘴就飙高音的架势。他只是唱，把每个字放平。",
            "“没有饭，没有水，我们怎么过夜？”有人喊。",
            "他没有回头。巷子里没有灯，他摸着墙走。",
            "船沉没在雾里，没人回头，江面上就只有几块浮木。",
            "他的话被淹没在掌声里，没多久，台上就只有他一个人。",
            "雨下了没多久，没等她撑伞，巷子里就只有水声。",
        )
        assert _rules(text)["zh.negation_parade"].count == 2

    def test_reverse_negation_skips_compound_words_dialogue_and_tag_questions(self):
        text = _lines(
            "“是我先来的，不是他。”她把票拍在窗口上。",
            "反正就是这样，不是谁都能改的。",
            "他也是这两年才学会的，不是天生就懂。",
            "是啊，不是谁都有这个耐心。",
            "他问是不是弄错了，不是他报的名。",
            "他是走了，不是吗？",
        )
        assert "zh.reverse_negation" not in _rules(text)
        assert "zh.reverse_negation" in _rules("气息拉满不断，是真嗓子，不是修音修出来的。\n")

    def test_trailer_only_scans_the_chapter_tail_and_narration(self):
        filler = (
            "院子里的灯还亮着，母亲把晒好的被子抱进屋里，他在门口帮着把竹竿收回来，又把水缸的盖子盖好。\n"
            * 16
        )
        early = "他把口琴收进兜里。没人知道他练了多久。\n" + filler
        assert "zh.trailer_ending" not in _rules(early)
        tail = early + _lines(
            "“没人知道下一场在哪儿。”老赵嘟囔着收拾谱架。",
            "钟声再度响起，比赛正式拉开序幕。",
            "没人知道，这才刚刚开头。",
            "一场从县城炸向省台的接力，正朝着他，缓缓压了过去。",
        )
        hit = _rules(tail)["zh.trailer_ending"]
        assert hit.count == 3  # 没人知道 / 这才刚刚开头 / 正朝着…压了过去
        assert not any("下一场" in e or "拉开序幕" in e or "练了多久" in e for e in hit.examples)

    def test_trailer_summary_ignores_time_skips_clauses_and_first_person_realisation(self):
        text = _lines(
            "就这样，一年的时间过去了，账本从抽屉挪进了保险柜。",
            "就这样，主仆二人都自责了一番，才结束了这个话题。",
            "等这一切结束了，我们就能过上平静幸福的生活了。",
            "就在他认为这一切都结束了的时候，门又被推开了。",
            "世间的这一刻，所有人都接受了命中注定的结局！",
            "加上装备的碾压，这一战的结果是注定的。",
            "他捏着那张纸，不知道这一切意味着什么。",
            "那一刻我终于明白，母亲当年为什么总在夜里哭。",
        )
        assert "zh.trailer_summary" not in _rules(text)
        assert (
            _rules("她把账单摊在桌上。\n这一切都结束了。这一夜注定无眠。\n")[
                "zh.trailer_summary"
            ].count
            == 2
        )


class TestDensityRules:
    CLICHE = _lines(
        "夜色静静笼罩着城市，远处霓虹隐约闪烁。",
        "林澈心中涌起一股说不清的情绪，仿佛某种预兆正在缓缓靠近。",
        "苏晚眼中闪过一丝复杂的神色，嘴角勾起一抹若有若无的笑意。",
        "她语气不容置疑，声音里透着不易察觉的冷意。",
        "林澈深吸一口气，淡淡开口，语气平静无波。",
        "苏晚指节泛白，目光锐利，沉默在两人之间蔓延。",
    )

    @pytest.mark.parametrize(
        "single",
        [
            "他看了她一眼，目光仿佛穿过了她。",
            "她的指尖在桌面上轻轻叩了一下。",
            "路灯像一只眼睛，亮了一整夜。",
            "他没说让她住，也没说不让，自己进里间去了。",
            "父亲的手停了一下，然后把绳子拉紧。",
            "那一刻，他终于明白了母亲的话。",
        ],
    )
    def test_a_single_occurrence_never_fires_any_density_rule(self, single):
        report = scan(single + "\n")
        assert [h for h in report.hits if h.kind == "density"] == []
        assert sum(report.counts.values()) >= 1

    def test_density_rule_needs_both_count_and_per_thousand_density(self):
        dense = scan(self.CLICHE)
        assert "zh.stock_phrase" in {h.rule for h in dense.hits}
        diluted_text = (
            self.CLICHE
            + "他把锄头靠在墙边，转身去灶房打水，水缸见了底，又走到井边摇了半天辘轳。\n" * 60
        )
        diluted = scan(diluted_text)
        assert (
            diluted.counts["zh.stock_phrase"] == dense.counts["zh.stock_phrase"]
        )  # 次数够，密度不够
        assert "zh.stock_phrase" not in {h.rule for h in diluted.hits}

    def test_dialogue_full_of_trigger_words_is_not_counted(self):
        quoted = "".join(f"他说：“{line}”\n" for line in self.CLICHE.splitlines())
        assert scan(quoted).counts["zh.stock_phrase"] == 0

    def test_micro_action_and_stock_reaction_and_simile_fire_on_clusters(self):
        micro = _lines(
            "父亲的手停了一下。绳在铁环上松了半圈。",
            "他把绳拉紧，在秆子上勒了一道印。",
            "他拍了两下，手背上沾了叶子。",
            "母亲切了一阵，停了。锅铲刮了一下锅底。",
            "他把线头绕了一下，又攥了一下石头。",
        )
        assert "zh.micro_action" in _rules(micro)
        reaction = _lines(
            "指尖在窗台上轻轻叩了一下。",
            "她望向窗外别处，指尖却在袖口里攥紧了一下。",
            "徐管事的语气平静得像在念一份货单。",
            "他扶着栏杆的那只手，指节泛白。",
            "指尖在窗棂上轻轻叩了一下。",
        )
        assert "zh.stock_reaction" in _rules(reaction)
        simile = _lines(
            "路灯像泡在脏水里的眼珠，光晕晃得人心里发毛。",
            "保安室的玻璃好像蒙了一层油，谁的脸贴上去都发灰。",
            "人群挤在台阶下，仿佛一团被水浇透的纸。",
            "周砚的声音像是老旧电梯里的报站声，卡在喉咙口。",
            "公告牌上的红字如同钉子，一颗一颗往墙上扎。",
            "孩子的哭声像从楼缝里漏出来的风，细得让人背后发凉。",
            "胸牌亮起来，像一块透明的旧手机屏。",
        )
        assert "zh.simile" in _rules(simile)

    def test_quoted_phrases_inside_quotes_or_as_citations_do_not_count_as_reactions(self):
        text = _lines(
            "他握扳手的手指发白，钢丝割开虎口，血顺着扳手滴进齿轮；机器仍旧卡着。",
            "她在引用栏抄下“指节泛白”，随后删掉，改回谈判破裂后的实际结果。",
        )
        assert scan(text).counts["zh.stock_reaction"] <= 1

    def test_action_list_and_stutter_fire_on_their_shape(self):
        listing = "她伸手拿起桌上的杯子，取过旁边的药瓶，拧开瓶盖，倒出两片药，端起水杯，仰头咽下去，放下杯子，推开椅子，转身走到门口。\n"
        assert "zh.action_list" in _rules(listing)
        stutter = _lines("他站起来。", "他走过去。", "门开了。", "风进来。", "他停住。", "心一沉。")
        assert "zh.period_stutter" in _rules(stutter)
        assert "zh.period_stutter" not in _rules(
            _lines("“走。”", "“快。”", "“跑。”", "“停。”", "“看。”", "“听。”")
        )


class TestWhitelist:
    TEXT = "他不是冷漠，而是绝望。\n"

    def test_whitelist_removes_the_hit_and_its_count(self):
        assert scan(self.TEXT, whitelist=["不是冷漠，而是绝望"]).counts["zh.negation_flip"] == 0
        assert scan(self.TEXT, whitelist=["冷漠"]).hits == ()  # 白名单落在命中片段内
        assert scan(self.TEXT, whitelist=[self.TEXT.strip()]).hits == ()  # 命中片段落在白名单内

    def test_unrelated_or_empty_whitelist_changes_nothing(self):
        assert "zh.negation_flip" in {
            h.rule for h in scan(self.TEXT, whitelist=["完全无关", ""]).hits
        }

    def test_whitelist_is_per_occurrence_not_per_rule(self):
        text = self.TEXT + "她不是害怕，是累了。\n"
        report = scan(text, whitelist=["冷漠"])
        assert report.counts["zh.negation_flip"] == 1


class TestLeakageAndLoops:
    @pytest.mark.parametrize(
        "leak",
        [
            "以下是续写的内容：",
            "好的，下面是第三章的正文。",
            "作为AI语言模型，我无法继续写下去。",
            "续写如下：",
            "（此处省略三百字）",
            "未完待续",
            "Sure, here is the next chapter.",
        ],
    )
    def test_meta_leakage_is_caught_in_narration(self, leak):
        text = f"{leak}\n\n林雾推开门，屋里没有人。\n"
        hit = _rules(text)["zh.meta_leak"]
        assert hit.kind == "pattern" and any(leak[:4] in e for e in hit.examples)

    def test_in_story_dialogue_and_ordinary_prose_are_not_leaks(self):
        text = _lines(
            "“作为AI，我会保护你。”机器人说。",
            "她说：“我无法继续写下去了。”",
            "以下几个人是昨天值夜的。",
            "他希望这封信能被看到。",
        )
        assert "zh.meta_leak" not in _rules(text)

    def test_pipeline_terms_only_count_outside_quotes(self):
        assert "zh.pipeline_term_leak" in _rules("细纲里写着他要离开。\n林雾推开门。\n")
        assert "zh.pipeline_term_leak" not in _rules("编剧念道：“这场的细纲还没写完。”\n")

    def test_long_sentence_repeated_three_times_is_a_loop(self):
        sentence = "林雾沿着潮湿的管道一路向前走，脚下的积水映出头顶昏黄的灯光"
        looped = (
            "\n\n".join(
                [
                    f"{sentence}。他停了停。",
                    f"她抬头望了一眼。{sentence}。",
                    f"{sentence}。风从通道尽头灌进来。",
                ]
            )
            + "\n"
        )
        assert _rules(looped)["zh.repeat_loop"].count == 1
        quoted = "\n\n".join(f"“{sentence}。”他一遍遍地念。" for _ in range(3)) + "\n"
        assert "zh.repeat_loop" not in _rules(quoted)

    def test_adjacent_identical_paragraphs_are_a_loop(self):
        para = "林雾沿着潮湿的管道一路向前走。"
        assert "zh.repeat_loop" in _rules(f"{para}\n\n{para}\n")
        assert "zh.repeat_loop" not in _rules("“走。”\n“走。”\n")


class TestExamples:
    def test_examples_are_exact_substrings_even_with_inline_dialogue_crlf_and_long_sentences(self):
        long_flip = (
            "他不是"
            + "因为害怕那处骇人的金属断口和" * 6
            + "而是"
            + "因为整条三号风道突然剧烈震颤起来" * 3
            + "。"
        )
        text = (
            "第 1 章 夜路\r\n\r\n"
            + "\r\n".join(
                [
                    "他说：“走吧。”然后不是冷漠，而是绝望地笑了笑。",
                    long_flip,
                    "声音不高，却压住了全场。",
                ]
            )
            + "\r\n"
        )
        report = scan(text)
        assert {"zh.negation_flip", "zh.voice_contrast"} <= {h.rule for h in report.hits}
        _assert_anchored(text, report)

    def test_chapter_title_line_is_not_counted_as_narration(self):
        body = "他推门出去，院子里的积雪还没化，风从巷口灌进来。\n" * 12
        assert scan("第 1 章 夜路里的灯火和风\n\n" + body).units == scan(body).units
