import unittest

from handoff_bench import PAGE, FrameAllocator, promotion_layout, allocation_usage


class AllocationTests(unittest.TestCase):
    def setUp(self):
        self.a = FrameAllocator(PAGE, 33 * PAGE)

    def test_entire_ram_gets_exclusive_frames(self):
        layout = promotion_layout(self.a, 'v1', 4*PAGE)
        self.assertEqual([m['gpa'] for m in layout['mappings']], list(range(0, 4*PAGE, PAGE)))
        self.assertEqual({m['offset'] for m in layout['mappings']}, self.a.grants['v1'].frames)






    def test_handoff_never_enumerates_granted_frames(self):
        self.a.allocate('v1', 4)
        class NoIteration(set):
            def __iter__(self):
                raise AssertionError('handoff scanned allocation')
        self.a.grants['v1'].frames = NoIteration(self.a.grants['v1'].frames)
        allocation_usage(self.a, 'v1', 4*PAGE)


if __name__=='__main__':unittest.main()
