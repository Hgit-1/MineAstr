"""A receipt can allow a nearby pickup, never a fictional backpack gain or a world block observation."""
import copy
import importlib
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
package = types.ModuleType('cave_receipt_test_package')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
proof = importlib.import_module(package.__name__ + '.cave_pickup_proof')
runner = importlib.import_module(package.__name__ + '.task_runner')


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.air = {'kind':'block_is','target':'ore','block':'minecraft:air'}
        self.goal = {'x':15,'y':41,'z':-22}
        self.source = {'id':'tools_break_raw_iron','state':'active','step':0,'depends_on':[],
                       'actions':[{'op':'dig_block','target':'ore'}],'done_when':[self.air]}
        self.pickup = {'id':'tools_raw_iron','state':'pending','step':0,'depends_on':[self.source['id']],
                       'actions':[{'op':'collect_items','item':proof.RAW,'count':1}], 'budget':{'seconds':20},
                       'requires':[{'fact':self.air}], 'done_when':[{'kind':'inventory_at_least','item':proof.RAW,'count':3}]}
        self.run = {'run_id':'r','world_id':'w','bot_uuid':'b','nodes':[self.source,self.pickup],
                    'targets':{'ore':{'dimension':'minecraft:overworld','name':'iron_ore',**self.goal}}}
        self.ev = {'run_id':'r','world_id':'w','bot_uuid':'b','dimension':'minecraft:overworld','epoch':'e','tick':101,
                   'blocks':{},'inventory':{proof.RAW:2,proof.PICK:1}}
        self.fly = {'task_id':'surv-r-123','node':self.source['id'],'epoch':'e','tick':95}
        self.task = {'task_id':'surv-r-123','task_type':'dig_block','state':'completed','goal':self.goal,
                     'block_before':'minecraft:iron_ore','block_after':'minecraft:air','mining_tool':proof.PICK,
                     'under_rock_roof':True,'mine_gallery':True,'cave_required':True,'break_actor':'b','break_dimension':'minecraft:overworld'}

    def test_three_mined_but_only_two_in_bag_leaves_pickup_eligible(self):
        self.assertTrue(proof.handoff(self.run,self.source,self.task,self.fly,self.ev))
        self.assertFalse(proof.handoff(self.run,self.source,self.task,self.fly,self.ev))
        self.source['state'] = 'verified'
        before = copy.deepcopy(self.ev)
        self.assertTrue(proof.allows(self.run,self.pickup,self.air,self.ev))
        proven, eligible, _ = runner.ready_survival_nodes(self.run,self.ev,0.)
        self.assertIsNone(proven)
        self.assertEqual(eligible,[self.pickup])
        self.assertEqual(self.ev,before)
        self.ev['inventory'][proof.RAW] = 3
        self.assertIs(runner.ready_survival_nodes(self.run,self.ev,0.)[0],self.pickup)

    def test_authorized_surface_break_only_unlocks_the_matching_pickup(self):
        task = dict(self.task, visible_iron=True, mine_gallery=False, under_rock_roof=False)
        self.assertFalse(proof.handoff(self.run, self.source, task, self.fly, self.ev))
        del task['cave_required']
        self.assertFalse(proof.handoff(self.run, self.source, dict(task,break_actor='other'), self.fly, self.ev))
        self.assertTrue(proof.handoff(self.run, self.source, task, self.fly, self.ev))
        self.assertEqual(self.ev['inventory'][proof.RAW], 2)

    def test_wrong_receipts_do_not_unlock_the_pickup(self):
        for field, value in [('task_id','surv-r-wrong'),('break_actor','other'),('break_dimension','minecraft:the_nether'),
                             ('goal',{'x':8,'y':9,'z':10}),('block_before','minecraft:coal_ore'),('block_after','minecraft:stone'),
                             ('mining_tool','minecraft:wooden_pickaxe'),('mine_gallery',False),('under_rock_roof',False),('state','failed')]:
            with self.subTest(field=field):
                self.assertFalse(proof.handoff(self.run,self.source,{**self.task,field:value},self.fly,self.ev))
        self.assertFalse(proof.handoff(self.run,self.source,self.task,{**self.fly,'epoch':'different'},self.ev))

    def test_ticket_cannot_substitute_for_another_block_or_explicitly_changed_world(self):
        self.assertTrue(proof.handoff(self.run,self.source,self.task,self.fly,self.ev))
        self.source['state'] = 'verified'
        for rule in ({**self.air,'target':'other'},self.pickup['done_when'][0]):
            self.assertFalse(proof.allows(self.run,self.pickup,rule,self.ev))
        for change in ({'tick':503},{'epoch':'old'},{'bot_uuid':'other'},{'blocks':{'ore':'minecraft:stone'}}):
            self.assertFalse(proof.allows(self.run,self.pickup,self.air,{**self.ev,**change}))
        self.run['targets']['ore']['z'] += 1
        self.assertFalse(proof.allows(self.run,self.pickup,self.air,self.ev))


if __name__ == '__main__':
    unittest.main()
