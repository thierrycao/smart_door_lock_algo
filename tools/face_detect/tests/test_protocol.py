import struct
import unittest
from tools.face_detect import protocol as p

class ProtocolTests(unittest.TestCase):
    def test_fragmentation_and_coalescing(self):
        wire=p.encode(p.HELLO,1,struct.pack('<I',2))
        decoder=p.Decoder();frames=[]
        for b in wire:frames.extend(decoder.feed(bytes([b])))
        self.assertEqual(frames,[p.Frame(p.HELLO,0,1,struct.pack('<I',2))])
        self.assertEqual(len(decoder.feed(wire+wire)),2)
        self.assertEqual(wire.hex(),'4355503200010000040000000100000002000000')
    def test_bad_length_and_noise(self):
        bad=p.HEADER.pack(b'CUP2',p.HELLO,0,0xffffffff,3)
        wire=p.encode(p.STATUS,4)
        self.assertEqual(p.Decoder().feed(b'noise'+bad+wire),[p.Frame(p.STATUS,0,4,b'')])
    def test_config_validation(self):
        self.assertEqual(len(p.checked_config(p.DEFAULTS)),40)
        for index,value in [(0,0),(0,4),(1,6),(2,float('nan')),(4,181),(6,241),(8,1.1),(9,-.1),(9,1.1),(1,1.5)]:
            values=list(p.DEFAULTS);values[index]=value
            with self.assertRaises(ValueError):p.checked_config(values)
    def test_image_result_correlation(self):
        image=struct.pack('<5I',3,17,1,320,240)+bytes(320*240)
        key,pixels=p.parse_image(image)
        result=bytearray(152);struct.pack_into('<3I',result,0,3,17,1)
        r=p.parse_result(result)
        self.assertEqual(key,(r['session'],r['frame'],r['static']))
        self.assertEqual(len(pixels),76800)
        with self.assertRaises(ValueError):p.parse_image(image[:-1])
    def test_shared_threshold_wire_position(self):
        wire=p.checked_config(p.DEFAULTS)
        self.assertAlmostEqual(struct.unpack_from('<f',wire,32)[0],.9)
        self.assertAlmostEqual(struct.unpack_from('<f',wire,36)[0],.5)
        self.assertEqual(struct.unpack_from('<I',wire)[0],5)

    def test_vga_fragmentation_and_arbitrary_dimensions(self):
        payload=struct.pack('<5I',5,7,0,640,480)+bytes(640*480)
        wire=p.encode(p.IMAGE,0,payload,2)
        d=p.Decoder(); frames=[]
        for start in range(0,len(wire),511): frames.extend(d.feed(wire[start:start+511]))
        self.assertEqual(len(frames),1)
        self.assertEqual(len(p.parse_image(frames[0].payload)[1]),307200)
        with self.assertRaises(ValueError): p.parse_image(payload[:-1])
        rotated=struct.pack('<5I',5,8,0,480,640)+bytes(480*640)
        self.assertEqual(len(p.parse_image(rotated)[1]),307200)

    def test_diagnostics_layout(self):
        b=bytearray(152)
        struct.pack_into('<i5Ifi5I3fif',b,80,27,1,1,512,1,5,.9,0,0,0,0,0,0,.8,.9,.95,1,.88)
        r=p.parse_result(b)
        self.assertEqual((r['track_id'],r['feature_dim'],r['feature_valid']),(27,512,1))
        self.assertAlmostEqual(r['face_valid_score'],.88,places=5)
        with self.assertRaises(ValueError): p.parse_result(bytes(80))
if __name__=='__main__':unittest.main()
