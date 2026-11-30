package com.acme.order.mapper;

import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Update;

@Mapper
public interface StockMapper {

    @Update("update t_stock set qty = qty - 1 where sku_id = #{skuId}")
    int deduct(Object order);

    @Update("update t_stock set qty = qty + 1 where sku_id = #{skuId}")
    int releaseByOrder(Long orderId);
}
