#include <stdbool.h>
#include <stdlib.h>
#include <stdio.h>
#include <unistd.h>
#include "goose_publisher.h"
#include "hal_thread.h"
int main(int argc,char**argv){
  LinkedList ds = LinkedList_create();
  LinkedList_add(ds, MmsValue_newBoolean(1));
  LinkedList_add(ds, MmsValue_newIntegerFromInt32(-1234));
  LinkedList_add(ds, MmsValue_newUnsignedFromUint32(70000));
  LinkedList_add(ds, MmsValue_newFloat(3.25f));
  MmsValue* bs = MmsValue_newBitString(2); MmsValue_setBitStringBit(bs,0,1); MmsValue_setBitStringBit(bs,1,0);
  LinkedList_add(ds, bs);
  MmsValue* q = MmsValue_newBitString(13); MmsValue_setBitStringBit(q,1,1);
  LinkedList_add(ds, q);
  MmsValue* t = MmsValue_newUtcTimeByMsTime(1765716000123ULL);
  LinkedList_add(ds, t);
  LinkedList_add(ds, MmsValue_newVisibleString("ABC"));
  MmsValue* st = MmsValue_createEmptyStructure(2);
  MmsValue_setElement(st,0,MmsValue_newBoolean(0));
  MmsValue_setElement(st,1,MmsValue_newIntegerFromInt32(7));
  LinkedList_add(ds, st);
  CommParameters p; p.appId=0x1001; p.dstAddress[0]=0x01;p.dstAddress[1]=0x0c;p.dstAddress[2]=0xcd;p.dstAddress[3]=0x01;p.dstAddress[4]=0x00;p.dstAddress[5]=0x01;
  p.vlanId=argc>2?atoi(argv[2]):0; p.vlanPriority=4;
  GoosePublisher pub = GoosePublisher_create(&p, argv[1]);
  if(!pub){printf("create failed\n");return 1;}
  GoosePublisher_setGoCbRef(pub,"SIMPLEIOGenericIO/LLN0$GO$gcbAnalogValues");
  GoosePublisher_setConfRev(pub,1);
  GoosePublisher_setDataSetRef(pub,"SIMPLEIOGenericIO/LLN0$AnalogValues");
  GoosePublisher_setTimeAllowedToLive(pub,500);
  GoosePublisher_setGoID(pub,"goid1");
  GoosePublisher_setSimulation(pub, 1);
  for(int i=0;i<3;i++){ GoosePublisher_publish(pub, ds); Thread_sleep(100);}
  GoosePublisher_increaseStNum(pub);
  GoosePublisher_publish(pub, ds);
  GoosePublisher_destroy(pub);
  return 0;
}
