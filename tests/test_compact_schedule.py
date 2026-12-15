"""Reference notation and lossless display projection, including old publications."""
from copy import deepcopy
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from app import planner,planner_render,planner_publish,cnvs_client
from app.planner_notation import week_label,lesson_label,room_label,VERSION

NS={'s':'http://www.w3.org/2000/svg'}


class CompactScheduleTests(unittest.TestCase):
    def state(self):return planner._empty()
    def lesson(self,**changes):
        return {'id':'l',**planner.LessonDraft(subject='Математический анализ',day='Понедельник',slot=1,groups=['g1'],weeks=list(range(1,17))).model_dump(),**changes}

    def test_reference_week_notation_is_exact(self):
        for weeks,wanted in [(list(range(1,17)),''),(list(range(1,17,2)),'Iн'),(list(range(2,17,2)),'IIн'),([10],'10н'),(list(range(1,13)),'1-12н'),([2,4,6,8],'2,4,6,8н')]:
            self.assertEqual(week_label(weeks,16),wanted)
        self.assertEqual(week_label([1,3,7,15],16),'1,3,7,15н')

    def test_week_17_is_explicit_and_never_added_to_pdf_base_cycle(self):
        self.assertEqual(week_label(list(range(1,17)),17),'')
        self.assertEqual(week_label(list(range(1,17,2)),17),'Iн')
        self.assertEqual(week_label([5,9,13,17],17),'5,9,13,17н')
        self.assertEqual(week_label(list(range(1,18)),17),'1-17н')
        self.assertEqual(week_label(list(range(1,18,2)),17),'Iн 1-17н')

    def test_labels_use_subgroups_and_do_not_change_full_data(self):
        lesson=self.lesson(weeks=list(range(1,17,2)),subgroup='1*');before=deepcopy(lesson)
        self.assertEqual(lesson_label(lesson,16),'Iн Мат. анализ лк (1*пг)')
        self.assertEqual(room_label({**lesson,'format':'дистанционно'}),'Дист.')
        self.assertEqual(lesson,before)
        self.assertEqual(lesson_label(self.lesson(subject='Мой специальный предмет'),16),'Мой специальный предмет лк')
        self.assertEqual(lesson_label(self.lesson(subject='Мат. анализ лк'),16),'Мат. анализ лк')

    def test_merged_block_is_drawn_once_per_group_and_full_details_remain(self):
        state=self.state();lesson=self.lesson(subject='НИР',lesson_type='блок',groups=['g1','g2'],duration=4,teacher='Преподаватель',notes='Подробное примечание')
        state['lessons']={'l':lesson};before=deepcopy(state)
        root=ET.fromstring(planner_render.sheet(state));cards=root.findall('s:g',NS)
        self.assertEqual(len(cards),2);self.assertTrue(all(card.attrib['data-duration']=='4' for card in cards))
        self.assertIn('Подробное примечание',' '.join(root.itertext()));self.assertEqual(state,before)
        state['lessons']['other']=self.lesson(id='other',weeks=[2],slot=2,subgroup='2')
        # Distinct contents in an intermediate slot prevent hiding that slot in a merged cell.
        root=ET.fromstring(planner_render.sheet(state));self.assertTrue(any(card.attrib['data-duration']=='1' for card in root.findall('s:g',NS)))

    def test_week_has_thin_grid_mirrored_days_course_footer_and_reference_colors(self):
        state=self.state();state['lessons']={'l':self.lesson()}
        root=ET.fromstring(planner_render.sheet(state));text=' '.join(root.itertext())
        self.assertEqual(root.attrib['width'],'3936')
        for day in ['ПН','ВТ','СР','ЧТ','ПТ','СБ']:self.assertEqual([n.text for n in root.findall('s:text',NS)].count(day),2)
        self.assertIn('Iн - нечетные',text);self.assertIn('*пг',text)
        self.assertTrue(any(node.attrib.get('fill')=='#fff56d' for node in root.findall('.//s:rect',NS)))
        self.assertLess(float(root.attrib['height']),2000)

    def test_publication_is_one_complete_week_and_legacy_six_image_receipt_still_verifies(self):
        state=self.state();state['revision']=7
        sheets=planner_publish.prepare_sheets(state);self.assertEqual(len(sheets),1)
        self.assertIn('СБ',sheets[0].svg)
        adapter=cnvs_client.SemesterBoardAdapter();plan=adapter.prepare(sheets)
        self.assertEqual(len(plan['content']['images']),1)
        for count in (1,6):
            previous=deepcopy(plan);previous['content']['images']*=count
            receipt={'id':'board','imported':{'images':count},'ids':{'images':['id'+str(i) for i in range(count)]}}
            snapshot={'images':[{'id':'id'+str(i),**image} for i,image in enumerate(previous['content']['images'])]}
            with patch.object(cnvs_client,'_request',return_value=snapshot) as request:
                result=adapter.verify(previous,receipt)
            self.assertEqual(len(result.image_ids),count);request.assert_called_once_with('GET','/api/boards/board')
