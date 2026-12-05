10 REM SECDUMP.BAS - read one sector of a 2DD disk with the HB-F1XD's
12 REM WD2793 directly and keep every byte the controller gives, also on
14 REM a data-field CRC error (status 08), which the disk ROM and a PC
16 REM USB floppy drive do not return. Three reads, each to RAM (&HD000,
18 REM &HD200, &HD400), then a copy to tape or a disk and a hex dump.
20 REM The machine code (lines 3000-3150) is at &HC000, below the Disk
22 REM BASIC work area (HIMEM &HDE78), so the disk ROM still works after
24 REM the run.
26 REM It turns interrupts off, puts disk ROM slot 3-0 in page 1, motor
28 REM on, RESTORE, SEEK, READ SECTOR (84h). It only reads the disk.
30 REM Use: load from tape (RUN"CAS:") or a disk (RUN"SECDUMP.BAS"),
32 REM put the disk to read (write-protected) in drive A, give an LSN
34 REM (Enter = 14; 2DD LSN 14 is C 0 H 1 R 6). Per read: st <status>
36 REM n<bytes> tmo<0 none, 1 seek, 2 read> and the sum of the 512 bytes
38 REM (mod 256). Then the number of byte positions that differ between
40 REM the three reads. S saves the three reads to tape:
42 REM BSAVE"CAS:SECDMP",&HD000,&HD5FF (1536 bytes); record the MSX tape
44 REM output to a WAV (44.1 kHz or more) for tools/wav2cas.py. D saves
46 REM them to SECDMP.BIN on the disk in drive A: first put in a
48 REM formatted disk that is not write-protected (not the original).
50 REM The dump shows 8 bytes a row: offset, bytes, text, and the row
52 REM sum, 4 pages of 16 rows.
54 REM Expected (emulator, hb_f1xd, 2026-12-02): a sector in the image's
56 REM .bad sidecar gives st 08 n 512 tmo 0 and the image's bytes, 0 bytes
58 REM differ; a good sector st 00 n 512. Expected (real drive): st 08 n
60 REM 512 on a data CRC error. Bytes past a short data field (gap, the
62 REM next ID and data) may differ between reads; the count shows it.
200 CLEAR 200,&HBFFF:DEFINT A-Z:DEFUSR=&HC000:DEF FNH$(X)=RIGHT$("0"+HEX$(X),2)
210 S=0:FOR I=0 TO 238:READ X:POKE &HC000+I,X:S=S+X:NEXT:READ X:IF S<>X THEN PRINT "DATA error":END
220 SCREEN 0:WIDTH 40:KEY OFF:CLS:PRINT "SECDUMP: disk to read in drive A."
230 PRINT "LSN (Enter = 14)";:LINE INPUT A$:L=14:IF A$<>"" THEN L=VAL(A$)
240 IF L<0 OR L>1439 THEN 230
250 C=L\18:H=(L MOD 18)\9:R=L MOD 9+1:POKE &HC0F0,C:POKE &HC0F1,H:POKE &HC0F2,R:POKE &HC0F3,0
260 PRINT "LSN";L;" C";C;" H";H;" R";R
270 FOR T=0 TO 2:X=USR(0):N=PEEK(&HC101)+256*PEEK(&HC102)
280 S=0:B=&HD000+T*512:FOR I=0 TO 511:X=PEEK(&HC200+I):POKE B+I,X:S=(S+X) AND 255:NEXT
290 PRINT "READ";T+1;" st ";FNH$(PEEK(&HC100));" n";N;" tmo";PEEK(&HC103);" sum ";FNH$(S)
300 NEXT
310 D=0:FOR I=0 TO 511:X=PEEK(&HD000+I):IF X<>PEEK(&HD200+I) OR X<>PEEK(&HD400+I) THEN D=D+1
320 NEXT:PRINT "Bytes that differ between reads:";D
330 PRINT "S: save to tape (start the recorder":PRINT "first). D: save to disk SECDMP.BIN"
340 PRINT "(swap in a formatted disk first).":PRINT "Other key: skip.";:K$=INPUT$(1):PRINT
350 IF K$="S" OR K$="s" THEN BSAVE "CAS:SECDMP",&HD000,&HD5FF:PRINT "Saved."
355 IF K$="D" OR K$="d" THEN BSAVE "SECDMP.BIN",&HD000,&HD5FF:PRINT "Saved."
360 PRINT "Press a key for the dump of read 1.";:K$=INPUT$(1)
370 FOR P=0 TO 3:CLS:PRINT "LSN";L;" read 1, page";P+1;"of 4"
380 FOR W=0 TO 15:A=P*128+W*8:PRINT RIGHT$("00"+HEX$(A),3);:S=0:T$=""
390 FOR I=0 TO 7:X=PEEK(&HD000+A+I):PRINT " ";FNH$(X);:S=(S+X) AND 255
400 IF X<32 OR X>126 THEN T$=T$+"." ELSE T$=T$+CHR$(X)
410 NEXT:PRINT " ";T$;" ";FNH$(S):NEXT
420 PRINT "Press a key.";:K$=INPUT$(1):NEXT
430 CLS:PRINT "Done.":END
3000 DATA 243,175,50,3,193,50,0,193,33,0,0,34,1,193,62,131
3010 DATA 38,64,205,36,0,243,62,128,50,253,127,58,241,192,50,252
3020 DATA 127,1,0,0,11,120,177,32,251,62,1,50,248,127,205,213
3030 DATA 192,56,85,58,240,192,50,251,127,62,17,50,248,127,205,213
3040 DATA 192,56,69,58,242,192,50,250,127,58,243,192,183,32,25,33
3050 DATA 0,194,62,132,205,161,192,58,248,127,50,0,193,183,17,0
3060 DATA 194,237,82,34,1,193,24,43,221,33,0,198,22,20,221,229
3070 DATA 225,62,196,213,205,161,192,209,58,248,127,221,119,6,1,7
3080 DATA 0,221,9,21,32,232,24,11,62,1,50,3,193,58,248,127
3090 DATA 50,0,193,175,50,253,127,58,193,252,38,64,205,36,0,251
3100 DATA 201,50,248,127,1,255,127,62,6,50,244,192,10,135,48,23
3110 DATA 240,21,32,248,29,32,245,58,244,192,61,50,244,192,32,236
3120 DATA 62,2,50,3,193,24,33,58,251,127,119,35,10,135,240,218
3130 DATA 204,192,195,199,192,30,4,1,0,0,58,255,127,230,64,200
3140 DATA 11,120,177,32,245,29,32,242,62,208,50,248,127,55,201
3150 DATA 27506
